"""Security controls of the local server, and an end-to-end case through the API."""
import io
import socket
import threading
import time
import zipfile
from pathlib import Path

import pytest
import requests

from sliceweave import config
from sliceweave.server import create_app


@pytest.fixture(scope="module")
def srv(tmp_path_factory):
    import uvicorn
    s = config.Settings(data_dir=str(tmp_path_factory.mktemp("d"))).ensure()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    app = create_app(s, "tok-xyz", port)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(50):
        try:
            requests.get(f"http://127.0.0.1:{port}/", timeout=0.5)
            break
        except requests.ConnectionError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True


def _session():
    s = requests.Session()
    s.trust_env = False
    return s


def _login(srv):
    s = _session()
    s.get(srv + "/login?token=tok-xyz", allow_redirects=False)
    csrf = s.get(srv + "/api/session").json()["csrf"]
    s.headers["X-SW-CSRF"] = csrf
    return s


def test_requires_login(srv):
    s = _session()
    assert s.get(srv + "/api/cases").status_code == 401
    assert s.get(srv + "/login?token=wrong", allow_redirects=False).status_code == 401


def test_host_header_checked(srv):
    assert _session().get(srv + "/", headers={"Host": "evil.example"}).status_code == 403


def test_login_csrf_origin(srv):
    s = _session()
    r = s.get(srv + "/login?token=tok-xyz", allow_redirects=False)
    assert r.status_code == 303 and "HttpOnly" in r.headers["set-cookie"] and "SameSite=strict" in r.headers["set-cookie"]
    csrf = s.get(srv + "/api/session").json()["csrf"]
    assert s.post(srv + "/api/cases", json={"case_id": "FET-T-9"}).status_code == 403
    assert s.post(srv + "/api/cases", json={"case_id": "FET-T-9"},
                  headers={"X-SW-CSRF": csrf, "Origin": "https://evil.example"}).status_code == 403
    assert s.post(srv + "/api/cases", json={"case_id": "MRN12345678"}, headers={"X-SW-CSRF": csrf}).status_code == 400
    assert s.post(srv + "/api/cases", json={"case_id": "FET-T-9"}, headers={"X-SW-CSRF": csrf}).status_code == 200
    r = s.get(srv + "/")
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_upload_import_plan_layers(srv, tmp_path):
    """NIfTI stacks uploaded through the API become a planned case with viewer layers."""
    import numpy as np

    from sliceweave.nifti import write_nifti
    s = _login(srv)
    assert s.post(srv + "/api/cases", json={"case_id": "API-T-1"}).ok
    rng = np.random.default_rng(1)
    files = []
    for n, (perm, name) in enumerate([((0, 1, 2), "ax"), ((0, 2, 1), "cor"), ((2, 0, 1), "sag")]):
        d = np.zeros((40, 40, 10), np.float32)
        d[8:32, 8:32, 2:8] = 100 + rng.random((24, 24, 6)) * 10
        A = np.eye(4)
        sp = np.array([1.0, 1.0, 4.0])
        A[:3, :3] = np.eye(3)[:, perm] * sp
        A[:3, 3] = -(A[:3, :3] @ (np.array(d.shape) - 1) / 2)
        p = tmp_path / f"{name}_haste.nii.gz"
        write_nifti(p, d, A, "test")
        files.append(("files", (p.name, p.read_bytes(), "application/octet-stream")))
    assert s.post(srv + "/api/cases/API-T-1/upload", files=files).ok
    assert s.post(srv + "/api/cases/API-T-1/import").ok
    for _ in range(120):
        j = s.get(srv + "/api/cases/API-T-1/job").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.5)
    assert j["status"] == "done", j
    case = s.get(srv + "/api/cases/API-T-1").json()
    assert len(case["stacks"]) == 3 and case["plan"]["mode"] in ("adult", "fetal")
    idx = s.get(srv + "/api/cases/API-T-1/grid").json()
    lid = idx["layers"][0]["id"]
    r = s.get(srv + f"/api/cases/API-T-1/layer?lid={lid}")
    assert r.ok and len(r.content) == int(np.prod(idx["grid"]["shape"]))


def test_no_result_no_export(srv):
    s = _login(srv)
    s.post(srv + "/api/cases", json={"case_id": "API-T-2"})
    r = s.post(srv + "/api/cases/API-T-2/export/nifti")
    assert r.status_code == 400 and "no reconstruction" in r.json()["error"]


@pytest.fixture
def result_case(srv, tmp_path):
    """A logged-in session, a case with a (tiny) result, and exports going to a temporary folder."""
    import numpy as np

    from sliceweave.nifti import write_nifti
    s = _login(srv)
    cid = f"EXP-T-{abs(hash(str(tmp_path))) % 9973}"
    assert s.post(srv + "/api/cases", json={"case_id": cid}).ok
    root = Path(s.get(srv + "/api/session").json()["data_dir"])
    out = root / "cases" / cid / "output"
    out.mkdir(parents=True, exist_ok=True)
    vol = np.random.default_rng(0).random((12, 12, 8)).astype(np.float32) * 1000
    for k in ("srr", "average"):
        write_nifti(out / f"{k}.nii.gz", vol, np.eye(4), "test")
    (out / "report.json").write_text("{}", encoding="utf-8")
    (out / "slices.csv").write_text("stack,slice\n", encoding="utf-8")
    dest = tmp_path / "My exports"
    dest.mkdir()
    r = s.put(srv + "/api/export-folder", json={"folder": f'"{dest}"'})  # as pasted from Explorer
    assert r.ok and r.json() == {"folder": str(dest), "is_default": False, "synced": None}
    yield s, cid, dest, out
    s.put(srv + "/api/export-folder", json={"folder": ""})


def test_exports_are_written_by_the_program_not_downloaded(srv, result_case):
    s, cid, dest, out = result_case
    names = set()
    for kind in ("nifti", "average", "csv", "bundle", "dicom"):
        r = s.post(srv + f"/api/cases/{cid}/export/{kind}")
        assert r.ok, r.text
        # the browser gets a short JSON answer: no file, no attachment header
        assert r.headers["content-type"] == "application/json" and "content-disposition" not in r.headers
        assert len(r.content) < 1000 and r.json()["folder"] == str(dest)
        names.add(r.json()["name"])
    ref = Path(__file__).parent / "data" / "dicom" / "MR_small.dcm"
    r = s.post(srv + f"/api/cases/{cid}/dicom-attached", files={"reference": ("reference.dcm", ref.read_bytes())})
    assert r.ok and r.headers["content-type"] == "application/json"
    names.add(r.json()["name"])
    assert {p.name for p in dest.iterdir()} == names and len(names) == 6  # and no partial files left
    srr = next(n for n in names if "_sliceweave_" in n and n.endswith(".nii.gz"))
    assert (dest / srr).read_bytes() == (out / "srr.nii.gz").read_bytes()
    with zipfile.ZipFile(dest / f"{cid}_sliceweave_dicom_study.zip") as z:
        assert z.testzip() is None and sum(n.startswith("SRR/") for n in z.namelist()) == 8
    # nothing is overwritten
    assert s.post(srv + f"/api/cases/{cid}/export/nifti").json()["name"] == srr.replace(".nii.gz", " (1).nii.gz")


def test_no_route_serves_a_file_as_a_download(srv, result_case):
    s, cid, _, _ = result_case
    for path in (f"/api/cases/{cid}/download/nifti", f"/api/cases/{cid}/download/bundle", f"/api/cases/{cid}/export/nifti"):
        assert s.get(srv + path).status_code in (404, 405)
    for path in ("/", "/static/app.js", "/api/session", f"/api/cases/{cid}"):
        assert "content-disposition" not in s.get(srv + path).headers


def test_export_folder_is_checked_and_remembered(srv, result_case, tmp_path):
    s, _, dest, _ = result_case
    root = Path(s.get(srv + "/api/session").json()["data_dir"])
    assert config.load(str(root)).export_dir == str(dest)
    for bad in ("exports", str(tmp_path / "missing"), str(Path(__file__).resolve())):
        assert s.put(srv + "/api/export-folder", json={"folder": bad}).status_code == 400
    assert s.get(srv + "/api/session").json()["export"]["folder"] == str(dest)  # unchanged after a refusal
    no_csrf = {"X-SW-CSRF": ""}
    assert s.put(srv + "/api/export-folder", json={"folder": str(tmp_path)}, headers=no_csrf).status_code == 403


def test_show_in_folder_only_for_files_saved_here(srv, result_case, monkeypatch):
    from sliceweave import savefile
    shown = []
    monkeypatch.setattr(savefile, "reveal", shown.append)
    s, cid, dest, _ = result_case
    r = s.post(srv + f"/api/cases/{cid}/export/csv").json()
    assert s.post(srv + "/api/export-folder/reveal", json={"id": r["id"]}).ok and shown == [dest / r["name"]]
    assert s.post(srv + "/api/export-folder/reveal", json={"id": str(dest)}).status_code == 400  # a path is not an id
    (dest / r["name"]).unlink()
    assert s.post(srv + "/api/export-folder/reveal", json={"id": r["id"]}).status_code == 400
    assert len(shown) == 1
