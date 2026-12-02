import json
import os
import pytest
import objcreator.archicad as archicad_mod
from objcreator.archicad import ArchicadLink, next_version_name
from objcreator.model import BuildResult, TextureRef


def test_next_version():
    assert next_version_name("Chair", []) == "Chair_v1"
    assert next_version_name("Chair", ["Chair_v1.gsm", "chair_v3.gsm", "Chair_v3_diff.jpg", "Other_v9"]) == "Chair_v4"


class Fake:
    def __init__(self, parts=()):
        self.parts = list(parts)
        self.calls = []

    def post(self, port, command, params, timeout):
        self.calls.append((port, command, params))
        if port != 19725:
            raise OSError("closed")
        if command == "GetAddOnVersion":                 # add-on command (TapirCommand), as real Tapir answers
            return {"version": "2.0.1"}
        if command == "GetAvailableLibraryParts":
            return {"libraryParts": [{"name": n} for n in self.parts]}
        if command == "GetAttributesByType":
            return {"attributes": [{"name": "Wood"}, {"name": "Steel"}]}
        if command == "CopyFilesIntoEmbeddedLibrary":
            for f in params["files"]:
                if f["path"].endswith(".gsm"):
                    self.parts.append(os.path.basename(f["path"])[:-4])
        return {}


class _Resp:
    def __init__(self, obj):
        self.body = json.dumps(obj).encode("utf-8")

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def link(monkeypatch):
    f = Fake(["Chair_v1"])
    l = ArchicadLink()
    monkeypatch.setattr(l, "_post", f.post)

    def fake_urlopen(req, timeout=None):              # top-level API.* command (not a TapirCommand)
        if not req.full_url.endswith(":19725"):
            raise OSError("closed")
        body = json.loads(req.data.decode("utf-8"))
        assert body == {"command": "API.GetProductInfo"}
        return _Resp({"succeeded": True, "result": {"version": 30}})

    monkeypatch.setattr(archicad_mod.urllib.request, "urlopen", fake_urlopen)
    l.fake = f
    return l


def test_connect_info_surfaces(link):
    assert link.connect() and link.port == 19725
    info = link.info()
    assert info["version"] == 30 and info["tapir_version"] == "2.0.1"
    assert link.list_surfaces() == ["Steel", "Wood"]


def test_embed_versions_and_verifies(link, tmp_path):
    g = tmp_path / "Chair_v1.gsm"
    g.write_bytes(b"x")
    t = tmp_path / "a.jpg"
    t.write_bytes(b"y")
    r = BuildResult(str(g), "", [TextureRef(str(t), "Chair_v2_diff.jpg")], 1, [], None, 0, 0, [], 8.0)
    out = link.embed(r)
    assert out["ok"] and out["name"] == "Chair_v2"
    cmd = [c for c in link.fake.calls if c[1] == "CopyFilesIntoEmbeddedLibrary"][0][2]
    assert cmd["targetFolder"] == "ObjectCreator" and cmd["overwriteIfExists"] is False
    assert out["files"] == ["Chair_v2.gsm", "Chair_v2_diff.jpg"]


def test_place(link):
    link.connect()
    link.place("Chair_v2.gsm", 1.0, 2.0)
    c = [c for c in link.fake.calls if c[1] == "CreateObjects"][0][2]
    assert c["objectsData"][0] == {"libraryPartName": "Chair_v2", "coordinates": {"x": 1.0, "y": 2.0, "z": 0.0}}


@pytest.mark.skipif(os.environ.get("OC_LIVE_AC") != "1", reason="live Archicad")
def test_live():
    l = ArchicadLink()
    assert l.connect()
    assert l.info()


def test_embed_explicit_name(link, tmp_path):
    g = tmp_path / "Chair_v1.gsm"
    g.write_bytes(b"x")
    r = BuildResult(str(g), "", [], 1, [], None, 0, 0, [], 8.0)
    out = link.embed(r, name="Stool")
    assert out["ok"] and out["name"] == "Stool" and out["gsm_name"] == "Stool.gsm"
    out2 = link.embed(r, name="Chair")                 # 'Chair' taken by nothing here -> kept
    assert out2["name"] == "Chair"
    out3 = link.embed(r, name="Stool")                 # now taken -> version bumped
    assert out3["name"] == "Stool_v1"


def test_sanitize_name():
    from objcreator.archicad import sanitize_name
    assert sanitize_name("chair_FINAL_final (2).3dm") == "chair"
    assert sanitize_name("rp_fabienne_percy_posed_001_60k.3dm") == "rp_fabienne_percy_posed_001_60k"
    assert sanitize_name("my-chair v3 copy.3dm") == "my-chair"
    assert sanitize_name("  ") == "Object" and sanitize_name("") == "Object"
    assert len(sanitize_name("a" * 100)) == 60
    assert sanitize_name("Oak Table (New).gsm") == "Oak_Table"
