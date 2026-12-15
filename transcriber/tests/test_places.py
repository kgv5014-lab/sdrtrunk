"""Local street list: Whisper hints, street-name cleanup, and building the list from OpenStreetMap."""

import csv
import json
import shutil
from pathlib import Path

import pytest

from sdrtrunk_transcriber import fetch_places, tiger
from sdrtrunk_transcriber.places import PlaceBook, core_name, route_number, spoken_ordinal
from sdrtrunk_transcriber.worker import build_prompt

EXAMPLE = Path(__file__).resolve().parents[1] / "places.example.csv"


@pytest.fixture(autouse=True)
def transcriber(monkeypatch):
    """Stands in for the running transcriber that fetch_places.main() asks to place every call on the map again.
    The real ask goes to 127.0.0.1:3000, the live system on this PC (conftest.py blocks it anyway)."""
    calls = {"rebuild": [], "progress": 0}

    def ask_map_rebuild(config):
        calls["rebuild"].append(config)
        return True

    def map_progress(config):
        calls["progress"] += 1
        return {"done": 3, "total": 3, "percent": 100, "finished": True, "eta": ""}

    monkeypatch.setattr(fetch_places, "ask_map_rebuild", ask_map_rebuild)
    monkeypatch.setattr(fetch_places, "map_progress", map_progress)
    return calls


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "places.csv"
    shutil.copy(EXAMPLE, path)
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write("South 25th Street,street,Palmer Township,,yes,70,,manual\n"
                "Main Street,street,Easton,,,20,,manual\n"
                "Maine Street,street,Allentown,,,10,,manual\n"
                "Oak Lane,street,Easton,,,10,,manual\n")
    return PlaceBook(path, prompt_chars=120)


@pytest.mark.parametrize("words,number", [
    ("second", 2), ("twenty second", 22), ("twenty-fifth", 25), ("thirteenth", 13), ("thirtieth", 30),
    ("twenty", None),
])
def test_spoken_ordinal(words, number):
    assert spoken_ordinal(words) == number


@pytest.mark.parametrize("words,number", [
    ("22", 22), ("twenty two", 22), ("two forty eight", 248), ("five twelve", 512), ("six eleven", 611),
    ("three seventy eight", 378), ("seventy eight", 78), ("two two", None),
])
def test_route_number(words, number):
    assert route_number(words) == number


@pytest.mark.parametrize("heard,written", [
    # Spoken numbers on streets and routes, written the way dispatch writes them.
    ("Engine 2011 responding to twenty fifth street", "Engine 2011 responding to 25th Street"),
    ("1201 Twenty-Second St.", "1201 22nd St."),
    ("crash on route twenty two westbound", "crash on Route 22 westbound"),
    ("route two forty eight at the bridge", "Route 248 at the bridge"),
    ("interstate seventy eight mile marker 71", "I-78 mile marker 71"),
    ("Route 22 already written", "Route 22 already written"),
    # Near misses fixed against the list.
    ("1201 Northamton Street, smoke showing", "1201 Northampton Street, smoke showing"),
    ("at Larry Holms Drive and Northampton St", "at Larry Holmes Drive and Northampton St"),
    ("Freemansberg Ave. by the school", "Freemansburg Avenue by the school"),
    ("on Stefco Boulevard", "on Stefko Boulevard"),
    # Spoken alias from the list.
    ("units to the circle for a fall", "units to Centre Square for a fall"),
    # Left alone: exact names, short names, unknown streets, everyday speech.
    ("123 Main Street", "123 Main Street"),
    ("Oak Lane and Elm Lane", "Oak Lane and Elm Lane"),
    ("Cherrywood Drive", "Cherrywood Drive"),
    ("en route twenty minutes out", "en route twenty minutes out"),
    ("first floor, second street on the left", "first floor, 2nd Street on the left"),
    ("on the way", "on the way"),
])
def test_normalize(book, heard, written):
    assert book.normalize(heard) == written


def test_unknown_streets_close_to_a_listed_one_are_fixed_only_when_long_enough(book):
    assert book.normalize("Cider Street") == "Cider Street"  # no Cedar Street in the list
    assert book.normalize("Hamiltun Street") == "Hamilton Street"


def test_near_misses_prefer_the_talkgroups_town(tmp_path):
    path = tmp_path / "places.csv"
    path.write_text("name,kind,municipality,rank\n"
                    "Walnut Street,street,Easton,10\n"
                    "Walnuts Street,street,Allentown,50\n", encoding="utf-8")
    book = PlaceBook(path)
    assert book.normalize("Walnutt Street", "Easton PD") == "Walnut Street"


def test_prompt_picks_the_talkgroups_town_first(book):
    terms = book.prompt_terms("Easton PD", "Police")
    prompt = build_prompt(terms, ["10-4"], ["Medic 2081"])
    # Most important last; Easton's streets outrank the bigger roads elsewhere.
    assert terms[-1] == "Northampton Street"
    assert "Larry Holmes Drive" in terms and "Hamilton Street" not in terms
    assert sum(len(t) + 2 for t in terms) <= 120
    assert prompt.endswith("10-4, Medic 2081")


def test_prompt_without_a_town_uses_the_biggest_places(book):
    terms = book.prompt_terms("County Fire Dispatch")
    assert "Route 22" in terms and "I-78" in terms
    assert "Main Street" not in terms  # not marked prompt


def test_config_areas_map_a_talkgroup_to_towns(tmp_path):
    shutil.copy(EXAMPLE, tmp_path / "places.csv")
    book = PlaceBook(tmp_path / "places.csv", prompt_chars=60, areas={"Station 20": ["Bethlehem"]})
    assert book.areas_for("Station 20 Fire") == ["bethlehem"]
    # A name that isn't in the list matches on its core name, so this covers the township too.
    both = PlaceBook(tmp_path / "places.csv", areas={"Station 20": ["City of Bethlehem"]})
    assert sorted(both.areas_for("Station 20 Fire")) == ["bethlehem", "bethlehem township"]
    assert sorted(book.areas_for("Bethlehem PD")) == ["bethlehem", "bethlehem township"]
    assert book.prompt_terms("Station 20 Fire")[-1] == "Broad Street"


def test_missing_file_is_harmless(tmp_path):
    book = PlaceBook(tmp_path / "nope.csv")
    assert book.prompt_terms("Easton PD") == []
    assert book.normalize("route twenty two") == "Route 22"


@pytest.mark.parametrize("name,core", [
    ("City of Bethlehem", "bethlehem"), ("Palmer Township", "palmer"), ("Wilson", "wilson"),
    ("Borough of Freemansburg", "freemansburg"),
])
def test_core_name(name, core):
    assert core_name(name) == core


# --- Building the list from OpenStreetMap -----------------------------------------------------------

def square(name, south, west, north, east, osm_id):
    ring = [(south, west), (south, east), (north, east), (north, west), (south, west)]
    return {"type": "relation", "id": osm_id, "tags": {"name": name},
            "members": [{"type": "way", "role": "outer",
                         "geometry": [{"lat": a, "lon": b} for a, b in ring[:3]]},
                        {"type": "way", "role": "outer",
                         "geometry": [{"lat": a, "lon": b} for a, b in ring[2:]]}]}


def line(osm_id, tags, *points):
    return {"type": "way", "id": osm_id, "tags": tags, "geometry": [{"lat": a, "lon": b} for a, b in points]}


TOWNS = {"elements": [square("Easton", 40.66, -75.24, 40.70, -75.19, 1),
                      square("Palmer Township", 40.70, -75.30, 40.76, -75.19, 2)]}
ROADS = {"elements": [
    line(10, {"highway": "primary", "name": "Northampton Street", "ref": "PA 611"}, (40.69, -75.23), (40.69, -75.20)),
    line(11, {"highway": "residential", "name": "Oak Lane"}, (40.67, -75.22), (40.671, -75.22)),
    line(12, {"highway": "secondary", "name": "Freemansburg Avenue"}, (40.68, -75.22), (40.72, -75.25)),
]}
ROUTES = {"elements": [
    ROADS["elements"][0],
    line(20, {"highway": "trunk", "ref": "US 22;PA 33"}, (40.71, -75.29), (40.71, -75.20)),
    line(21, {"highway": "motorway", "ref": "I 78"}, (40.60, -75.40), (40.60, -75.20)),
]}
LANDMARKS = {"elements": [
    {"type": "way", "id": 30, "tags": {"amenity": "hospital", "name": "St. Luke's Easton Campus"},
     "center": {"lat": 40.68, "lon": -75.21}},
    {"type": "node", "id": 31, "tags": {"leisure": "park", "name": "Hackett Park"}, "lat": 40.675, "lon": -75.23},
]}


def test_towns_lookup():
    towns = fetch_places.Towns(TOWNS["elements"])
    assert towns.find(40.69, -75.21) == "Easton"
    assert towns.find(40.73, -75.25) == "Palmer Township"
    assert towns.find(40.60, -75.30) is None


def test_town_query_asks_for_member_outlines():
    # "out tags" leaves out relation members, which left every place without a town.
    assert "out body geom;" in fetch_places.queries(fetch_places.DEFAULT_BBOX)["towns"]


def test_route_names():
    assert fetch_places.route_names("US 22;PA 33") == ["Route 22", "Route 33"]
    assert fetch_places.route_names("I 78") == ["I-78"]
    assert fetch_places.route_names("SR 2012") == []


def test_build_ranks_and_places_everything():
    rows, geo = fetch_places.build(ROADS, ROUTES, LANDMARKS, TOWNS)
    found = {(r["name"], r["municipality"]): r for r in rows}

    assert ("Freemansburg Avenue", "Easton") in found and ("Freemansburg Avenue", "Palmer Township") in found
    assert found[("Northampton Street", "Easton")]["rank"] > found[("Oak Lane", "Easton")]["rank"]
    assert {"Route 22", "Route 33", "Route 611", "I-78"} <= {r["name"] for r in rows if r["kind"] == "route"}
    assert found[("I-78", "")]["prompt"] == "yes"
    assert found[("St. Luke's Easton Campus", "Easton")]["kind"] == "landmark"
    assert found[("St. Luke's Easton Campus", "Easton")]["osm_id"] == "way/30"
    assert all(r["source"] == "osm" for r in rows)

    assert len(geo["ways"]) == 5  # the named route isn't listed twice
    northampton = next(w for w in geo["ways"] if w["id"] == "way/10")
    assert northampton["municipalities"] == ["Easton"] and len(northampton["geometry"]) == 2
    assert {l["name"] for l in geo["landmarks"]} == {"St. Luke's Easton Campus", "Hackett Park"}
    assert {m["name"] for m in geo["municipalities"]} == {"Easton", "Palmer Township"}


def test_main_writes_both_files_and_keeps_hand_made_rows(tmp_path, monkeypatch, transcriber):
    out = tmp_path / "places.csv"
    out.write_text("name,kind,municipality,spoken,prompt,rank,osm_id,source\n"
                   "Centre Square,landmark,Easton,the Circle,yes,70,,Ken\n"
                   "Route 22,route,,,yes,100,,example\n"
                   "Old Road,street,Easton,,,5,way/1,osm\n", encoding="utf-8")
    answers = {"roads": ROADS, "routes": ROUTES, "landmarks": LANDMARKS, "towns": TOWNS}
    asked = []

    def fake_overpass(query, url):
        name = next(n for n, q in fetch_places.queries(fetch_places.DEFAULT_BBOX).items() if q == query)
        asked.append(name)
        return answers[name]

    monkeypatch.setattr(fetch_places, "overpass", fake_overpass)
    def no_census(county, cache):
        raise tiger.CensusError("Census site down")

    monkeypatch.setattr(tiger, "download", no_census)
    # A failed house-number download doesn't fail the street list.
    assert fetch_places.main(["--out", str(out), "--geo", str(tmp_path / "geo.json"),
                              "--cache", str(tmp_path / "cache"), "--ranges", str(tmp_path / "ranges.json"),
                              "--config", str(tmp_path / "no-config.toml")]) == 0
    assert not (tmp_path / "ranges.json").exists()
    # The map rebuild was asked for (and waited on) only through the stand-in, never the live transcriber.
    assert transcriber["rebuild"] == [None] and transcriber["progress"] == 1

    with open(out, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["name"] == "Centre Square" and rows[0]["source"] == "Ken"
    assert "Old Road" not in {r["name"] for r in rows}
    assert sum(1 for r in rows if r["name"] == "Route 22") == 1
    assert sorted(asked) == ["landmarks", "roads", "routes", "towns"]
    assert json.loads((tmp_path / "geo.json").read_text())["ways"]

    book = PlaceBook(out)
    assert book.normalize("smoke at Northamton Street") == "smoke at Northampton Street"


@pytest.fixture
def overpass_servers(monkeypatch):
    """Local stand-ins for Overpass servers. Each answers from its own list of replies in turn:
    "cut" sends half a reply and hangs up, "busy" is HTTP 429, anything else is sent as JSON."""
    import http.server
    import threading

    monkeypatch.setattr(fetch_places.time, "sleep", lambda _s: None)
    servers = []

    def start(*replies):
        replies = list(replies)
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                hits.append(1)
                reply = replies.pop(0) if replies else "busy"
                if reply == "busy":
                    self.send_response(429)
                    self.end_headers()
                    return
                body = json.dumps({"elements": []} if reply == "cut" else reply).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body) * 2 if reply == "cut" else len(body)))
                self.end_headers()
                self.wfile.write(body)
                if reply == "cut":
                    self.wfile.flush()
                    self.close_connection = True

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/api/interpreter", hits

    yield start
    for server in servers:
        server.shutdown()


@pytest.mark.allow_local_server
def test_cut_off_downloads_are_retried(overpass_servers):
    url, hits = overpass_servers("cut", {"elements": [{"id": 1}]})
    assert fetch_places.overpass("q", url) == {"elements": [{"id": 1}]}
    assert len(hits) == 2


@pytest.mark.allow_local_server
def test_next_server_is_tried_when_one_keeps_failing(overpass_servers, monkeypatch):
    bad, bad_hits = overpass_servers("cut", "busy", {"elements": [], "remark": "runtime error: Query timed out"})
    good, _ = overpass_servers({"elements": [{"id": 2}]})
    monkeypatch.setattr(fetch_places, "OVERPASS_MIRRORS", [bad, good])
    assert fetch_places.overpass("q") == {"elements": [{"id": 2}]}
    assert len(bad_hits) == 3


@pytest.mark.allow_local_server
def test_failed_download_changes_nothing_and_keeps_what_worked(overpass_servers, tmp_path, transcriber):
    out = tmp_path / "places.csv"
    out.write_text("name,kind\nMain Street,street\n", encoding="utf-8")
    good_answers = [{"elements": []}] * 2  # roads and routes download, landmarks never does
    url, hits = overpass_servers(*good_answers)
    # --ranges "": no house-number download from the Census, and no address-ranges.json in the working folder.
    args = ["--url", url, "--out", str(out), "--geo", str(tmp_path / "geo.json"), "--cache", str(tmp_path / "cache"),
            "--ranges", "", "--config", str(tmp_path / "no-config.toml"), "--no-wait"]

    assert fetch_places.main(args) == 1
    assert out.read_text(encoding="utf-8") == "name,kind\nMain Street,street\n"
    assert not (tmp_path / "geo.json").exists()
    assert sorted(p.name for p in (tmp_path / "cache").iterdir()) == ["roads.json", "routes.json"]

    # The next run only asks for what's missing.
    url2, hits2 = overpass_servers({"elements": []}, {"elements": []})
    args[1] = url2
    assert fetch_places.main(args) == 0
    assert len(hits2) == 2
    assert transcriber["rebuild"] == [None] and transcriber["progress"] == 0  # only the run that worked; --no-wait


@pytest.mark.parametrize("tags,expected", [
    ({"highway": "motorway_junction", "ref": "75"}, ("Exit 75", "exit", fetch_places.EXIT_RANK)),
    ({"highway": "motorway_junction", "ref": "51B;51"}, ("Exit 51B", "exit", fetch_places.EXIT_RANK)),
    ({"highway": "primary", "bridge": "yes", "bridge:name": "Free Bridge", "name": "Northampton Street"},
     ("Free Bridge", "bridge", fetch_places.BRIDGE_RANK)),
    ({"man_made": "bridge", "name": "Hill to Hill Bridge"}, ("Hill to Hill Bridge", "bridge", fetch_places.BRIDGE_RANK)),
    ({"shop": "supermarket", "name": "Giant"}, ("Giant", "shop=supermarket", 45)),
    ({"shop": "electronics", "name": "Best Buy"}, ("Best Buy", "shop=electronics", fetch_places.SHOP_RANK)),
    ({"amenity": "social_facility", "name": "Arden Courts"}, ("Arden Courts", "amenity=social_facility", 35)),
    ({"landuse": "residential", "name": "Hampton Woods"}, ("Hampton Woods", "landuse=residential", 35)),
    ({"amenity": "hospital", "building": "apartments", "name": "X"}, ("X", "amenity=hospital", 85)),
])
def test_landmark_name(tags, expected):
    assert fetch_places.landmark_name(tags) == expected


def test_more_kinds_of_places_are_downloaded():
    query = fetch_places.queries(fetch_places.DEFAULT_BBOX)
    assert "|service)$" in query["roads"]
    for wanted in ('"shop"="supermarket"', '"amenity"="fuel"', '"landuse"="residential"', '"bridge:name"',
                   '"highway"="motorway_junction"', '"leisure"="golf_course"', '"amenity"="place_of_worship"'):
        assert wanted in query["landmarks"]


def test_bridges_exits_and_stores_become_landmarks():
    extra = {"elements": LANDMARKS["elements"] + [
        {"type": "node", "id": 40, "tags": {"highway": "motorway_junction", "ref": "75"}, "lat": 40.69, "lon": -75.22},
        {"type": "way", "id": 41, "tags": {"shop": "supermarket", "name": "Giant"}, "center": {"lat": 40.72, "lon": -75.25}},
        {"type": "node", "id": 42, "tags": {"amenity": "fuel"}, "lat": 40.69, "lon": -75.21},  # no name: skipped
    ]}
    rows, geo = fetch_places.build(ROADS, ROUTES, extra, TOWNS)
    found = {(r["name"], r["municipality"]): r for r in rows}
    assert found[("Exit 75", "Easton")]["kind"] == "landmark"
    assert found[("Giant", "Palmer Township")]["osm_id"] == "way/41"
    assert {"exit", "shop=supermarket"} <= {l["type"] for l in geo["landmarks"]}
    assert len(geo["landmarks"]) == 4


def test_spoken_exits_only_for_exits_in_the_list(tmp_path):
    path = tmp_path / "places.csv"
    path.write_text("name,kind,municipality\nExit 75,landmark,Easton\nExit 51B,landmark,Bethlehem\n", encoding="utf-8")
    book = PlaceBook(path)
    assert book.normalize("crash at exit seventy five westbound") == "crash at Exit 75 westbound"
    assert book.normalize("disabled at exit fifty one b") == "disabled at Exit 51B"
    assert book.normalize("take the exit two miles up") == "take the exit two miles up"


def test_old_map_area_in_config_is_moved_north(tmp_path):
    from sdrtrunk_transcriber.config import MAP_AREA, load_config
    old = tmp_path / "config.toml"
    old.write_text("[map]\narea = [40.50, -75.62, 40.78, -75.17]\n")
    assert load_config(old).map.area == list(MAP_AREA)
    own = tmp_path / "own.toml"
    own.write_text("[map]\narea = [40.4, -75.7, 40.8, -75.1]\n")
    assert load_config(own).map.area == [40.4, -75.7, 40.8, -75.1]     # a box picked by hand stays
    assert MAP_AREA[2] > 40.87 and MAP_AREA[3] > -75.10                # Bangor, Pen Argyl, Portland


def test_fetch_uses_the_maps_area_and_asks_for_a_rebuild(tmp_path, monkeypatch):
    (tmp_path / "config.toml").write_text("[map]\narea = [40.5, -75.6, 40.9, -75.1]\n[server]\nport = 3999\n")
    seen, asked = [], []
    monkeypatch.setattr(fetch_places, "cached", lambda d, name, query, f: seen.append(query) or {"elements": []})
    monkeypatch.setattr(fetch_places, "ask_map_rebuild", lambda config: asked.append(config.server.port))
    monkeypatch.chdir(tmp_path)
    assert fetch_places.main(["--ranges", ""]) == 0
    assert all("40.50000,-75.60000,40.90000,-75.10000" in q for q in seen)
    assert asked == [3999]
