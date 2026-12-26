"""Developer tool: build data/birds.json from BirdNET's location model.

Not needed to run the app. In a separate environment:
    pip install "birdnet[onnx]"
    python tools/make_bird_lists.py <rg_cities1000.csv> <BirdNET labels_raw*.csv>

The first file is in the reverse_geocoder package; the second is in the BirdNET
acoustic 3.0 download and says which species are birds.

For each US state and each other country in the app's menu it samples spread-out
towns across the year and keeps every bird the model rates at THRESHOLD or more.
BirdNET 3.0 models: Apache 2.0, K. Lisa Yang Center for Conservation Bioacoustics.
"""
import csv
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

THRESHOLD = 0.10
COUNTRIES = {"AU": "AUS", "BR": "BRA", "CA": "CAN", "CN": "CHN", "DE": "DEU", "FI": "FIN", "FR": "FRA",
             "GB": "GBR", "IN": "IND", "JP": "JPN", "KE": "KEN", "MX": "MEX", "NO": "NOR", "NZ": "NZL",
             "SE": "SWE", "TZ": "TZA", "ZA": "ZAF"}
STATES = {"Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA", "Colorado": "CO",
          "Connecticut": "CT", "Delaware": "DE", "Washington, D.C.": "DC", "Florida": "FL", "Georgia": "GA",
          "Hawaii": "HI", "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS",
          "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA",
          "Michigan": "MI", "Minnesota": "MN", "Mississippi": "MS", "Missouri": "MO", "Montana": "MT",
          "Nebraska": "NE", "Nevada": "NV", "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM",
          "New York": "NY", "North Carolina": "NC", "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK",
          "Oregon": "OR", "Pennsylvania": "PA", "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD",
          "Tennessee": "TN", "Texas": "TX", "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA",
          "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY"}
# Kept as SpeciesNet's own label instead: in a yard these are poultry, not wild birds.
POULTRY = {"Gallus gallus", "Pavo cristatus", "Numida meleagris"}
# American names where BirdNET uses the international one.
AMERICAN = {
    "American Cliff Swallow": "Cliff Swallow", "American White Ibis": "White Ibis",
    "American Yellow Warbler": "Yellow Warbler", "American Black Swift": "Black Swift",
    "American Bushtit": "Bushtit", "American Dusky Flycatcher": "Dusky Flycatcher",
    "American Grey Flycatcher": "Gray Flycatcher", "Atlantic White Tern": "White Tern",
    "Black-necked Grebe": "Eared Grebe", "Black-throated Loon": "Arctic Loon",
    "Black-winged Kite": "Black-shouldered Kite", "Brant Goose": "Brant",
    "Chukar Partridge": "Chukar", "Common Pheasant": "Ring-necked Pheasant",
    "Common Starling": "European Starling", "Grey Plover": "Black-bellied Plover",
    "Hudsonian Whimbrel": "Whimbrel", "Little Auk": "Dovekie", "Northern House Wren": "House Wren",
    "Northern Raven": "Common Raven", "Painted Whitestart": "Painted Redstart",
    "Rock Dove": "Rock Pigeon", "Rough-legged Buzzard": "Rough-legged Hawk",
    "Sage Grouse": "Greater Sage-Grouse", "Sand Martin": "Bank Swallow",
    "Two-barred Crossbill": "White-winged Crossbill", "Western Cattle Egret": "Cattle Egret",
}


def american(name):
    name = AMERICAN.get(name, name)
    name = name.replace("Grey", "Gray").replace("-grey", "-gray")
    # "Eastern Screech Owl" -> "Eastern Screech-Owl", as American guides print it.
    for a, b in (("Screech", "Owl"), ("Night", "Heron"), ("Ground", "Dove"), ("Collared", "Dove"),
                 ("Wood", "Pewee"), ("Storm", "Petrel"), ("Scrub", "Jay"), ("Pygmy", "Owl"),
                 ("Whistling", "Duck"), ("Rosy", "Finch"), ("Golden", "Plover"), ("Prairie", "Chicken")):
        if name.endswith(f" {a} {b}"):
            name = name[: -len(f"{a} {b}")] + f"{a}-{b}"
    return name


def spread(points, n):
    """Pick up to n points far apart (farthest-point sampling)."""
    chosen = [points[0]]
    dist = [1e9] * len(points)
    while len(chosen) < min(n, len(points)):
        a = chosen[-1]
        dist = [min(d, (p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2) for d, p in zip(dist, points)]
        i = max(range(len(points)), key=dist.__getitem__)
        if dist[i] == 0:
            break
        chosen.append(points[i])
    return chosen


def birds_near(job):
    """Every species expected near these towns at any time of year."""
    import birdnet
    area, points = job
    geo = birdnet.load("geo", "3.0", "onnx")
    species = set()
    for lat, lon in points:
        species |= {str(s) for s in geo.predict(lat, lon, min_confidence=THRESHOLD).to_set()}
    return area, species


def main():
    areas = {}
    with open(sys.argv[1], encoding="utf-8") as f:
        for row in csv.DictReader(f):
            point = (float(row["lat"]), float(row["lon"]))
            if row["cc"] == "US" and row["admin1"] in STATES:
                areas.setdefault(f"USA-{STATES[row['admin1']]}", []).append(point)
            elif row["cc"] in COUNTRIES:
                areas.setdefault(COUNTRIES[row["cc"]], []).append(point)
    missing = (set(STATES.values()) - {a[4:] for a in areas}) | (set(COUNTRIES.values()) - set(areas))
    if missing:
        sys.exit(f"no towns for {missing}")

    birds = birds_in(sys.argv[2])
    jobs = [(a, spread(sorted(p), 10 if a.startswith("USA-") else 30)) for a, p in sorted(areas.items())]
    found = {}
    with ProcessPoolExecutor(6) as pool:
        for area, species in pool.map(birds_near, jobs):
            found[area] = {tuple(s.split("_", 1)) for s in species if s.split("_", 1)[0] in birds - POULTRY}
            print(area, len(found[area]), "birds", flush=True)
    found["USA"] = set().union(*(v for k, v in found.items() if k.startswith("USA-")))

    everything = sorted(set().union(*found.values()))
    index = {s: i for i, s in enumerate(everything)}
    out = {"source": "BirdNET geo model 3.0", "threshold": THRESHOLD,
           "species": [[sci, american(common)] for sci, common in everything],
           "regions": {k: sorted(index[s] for s in v) for k, v in sorted(found.items())}}
    path = Path(__file__).parent.parent / "data" / "birds.json"
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(len(everything), "species,", path.stat().st_size, "bytes")


def birds_in(labels_csv):
    with open(labels_csv, encoding="utf-8-sig") as f:
        return {r["scientific_name"] for r in csv.DictReader(f) if r["taxon_group"] == "Aves"}


if __name__ == "__main__":
    main()
