"""Synthetic data generator for the eVTOL scheduling project (v1).

Builds four input tables for the scheduling model and saves them to data/:
    sites.csv, fleet.csv, routes.csv, requests.csv

Conventions
    - Time is integer minutes after 07:00. The operating day is minutes 0 to 720.
    - Space is a flat x/y grid in km, with the hub at (0, 0).
    - All randomness comes from one generator, rng, passed into each function.

Run it with:  python synth_data.py
"""

import os

import numpy as np
import pandas as pd


PARAMS = {
    "seed": 42,

    # --- sites ---
    "n_cities": 4,                 # plus 1 hub, so 5 vertiports
    "city_xy_range_km": 30,        # city x and y each drawn from -30 to 30
    "hub_pads": 3,
    "hub_chargers": 4,
    "city_pads_min": 1,            # city pads, either 1 or 2 
    "city_pads_max": 2,
    "city_chargers_per_pad": 1,

    # --- fleet ---
    "n_aircraft": 6,
    "n_at_hub": 3,                 # 3 at hub, 3 spread between cities 
    "battery_kwh": 150,
    "start_charge_min": 0.6,       # fraction of battery
    "start_charge_max": 0.9,
    "min_charge_frac": 0.10,
    "seats": 4,

    # --- flight physics ---
    "cruise_speed_kmh": 240,
    "hover_kw": 360,
    "cruise_kw": 120,
    "charger_kw": 300,
    "t_taxi_min": 1,
    "t_vert_min": 1,
    "turnaround_min": 10,

    # not sure about how we wanna do peak times 
    # --- demand ---
    "day_length_min": 720,         # 07:00 to 19:00
    "requests_per_aircraft": 10,
    "peak_times_min": [90, 600],   # 08:30 and 17:00
    "peak_sd_min": 45,
    "peak_share": [0.35, 0.35],    # the other 0.30 are spread evenly across the day
    "hub_trip_share": 0.8,
    "prebooked_share": 0.6,
    "ondemand_notice_min_min": 10, # on-demand notice - random between 10 to 30 mins
    "ondemand_notice_max_min": 30,
    "max_wait_min": 15,
}


def make_sites(params, rng):
    """One row per vertiport: the hub first, then the cities C1, C2, ..."""
    n_cities = params["n_cities"]
    r = params["city_xy_range_km"]

    site_id = ["HUB"]
    site_type = ["hub"]
    x_km = [0.0]
    y_km = [0.0]
    n_pads = [params["hub_pads"]]
    n_chargers = [params["hub_chargers"]]

    for i in range(n_cities):
        # city location: x and y each anywhere from -r to r km, all equally likely
        x = rng.uniform(-r, r)
        y = rng.uniform(-r, r)

        # number of landing pads at this city: a whole number from 1 to 3
        pads = rng.integers(params["city_pads_min"], params["city_pads_max"] + 1)

        site_id.append("C" + str(i + 1))
        site_type.append("city")
        x_km.append(round(x, 2))
        y_km.append(round(y, 2))
        n_pads.append(int(pads))
        n_chargers.append(int(pads * params["city_chargers_per_pad"]))

    sites = pd.DataFrame({
        "site_id": site_id,
        "site_type": site_type,
        "x_km": x_km,
        "y_km": y_km,
        "n_pads": n_pads,
        "n_chargers": n_chargers,
    })
    return sites


def make_fleet(sites, params, rng):
    """One row per aircraft: where it starts the day and how charged it is."""
    n_aircraft = params["n_aircraft"]
    n_at_hub = params["n_at_hub"]
    hub = "HUB"
    cities = list(sites.loc[sites["site_type"] == "city", "site_id"])

    # the first n_at_hub aircraft start at the hub, the rest go round the cities in turn
    start_site = []
    for i in range(n_aircraft):
        if i < n_at_hub:
            start_site.append(hub)
        else:
            start_site.append(cities[(i - n_at_hub) % len(cities)])

    # start charge
    start_charge = rng.uniform(params["start_charge_min"],
                               params["start_charge_max"], n_aircraft).round(2)

    fleet = pd.DataFrame({
        "aircraft_id": range(1, n_aircraft + 1),
        "start_site": start_site,
        "start_charge": start_charge,
        "battery_kwh": params["battery_kwh"],
    })
    return fleet


def make_routes(sites, params):
    """One row per ordered pair of different sites. No randomness: it follows from sites.

    flight_time_min = 2*taxi + 2*vertical + cruise time, rounded up to a whole minute
    energy_kwh      = hover power * vertical time (take-off + landing)
                      + cruise power * cruise time   (using the exact, unrounded cruise time)
    """
    t_taxi = params["t_taxi_min"]
    t_vert = params["t_vert_min"]
    speed = params["cruise_speed_kmh"]

    rows = []
    for _, a in sites.iterrows():
        for _, b in sites.iterrows():
            if a["site_id"] == b["site_id"]:
                continue

            # straight-line distance
            distance_km = np.sqrt((b["x_km"] - a["x_km"]) ** 2 + (b["y_km"] - a["y_km"]) ** 2)

            cruise_min = distance_km / speed * 60
            flight_time_min = int(np.ceil(2 * t_taxi + 2 * t_vert + cruise_min))

            # divide minutes by 60 to turn kW into kWh
            hover_kwh = 2 * params["hover_kw"] * (t_vert / 60)
            cruise_kwh = params["cruise_kw"] * (cruise_min / 60)
            energy_kwh = hover_kwh + cruise_kwh

            rows.append({
                "origin": a["site_id"],
                "destination": b["site_id"],
                "distance_km": round(distance_km, 2),
                "flight_time_min": flight_time_min,
                "energy_kwh": round(energy_kwh, 2),
            })

    routes = pd.DataFrame(rows)
    return routes


def make_requests(sites, params, rng):
    """One row per passenger request (one request = one flight)."""
    n_requests = params["requests_per_aircraft"] * params["n_aircraft"]
    day = params["day_length_min"]
    cities = list(sites.loc[sites["site_type"] == "city", "site_id"])

    # probabilities of the three time groups: morning peak, evening peak, background
    background_share = 1 - sum(params["peak_share"])
    group_probs = params["peak_share"] + [background_share]

    rows = []
    for _ in range(n_requests):

        # --- ready time ---
        # pick which group this request belongs to (0 = morning, 1 = evening, 2 = background)
        group = rng.choice(3, p=group_probs)
        if group < 2:
            # peak request: bell curve centred on the peak time, spread peak_sd_min
            t = rng.normal(params["peak_times_min"][group], params["peak_sd_min"])
        else:
            # background request: any minute of the day equally likely
            t = rng.uniform(0, day)
        ready_time = int(round(min(max(t, 0), day)))

        # --- origin and destination ---
        # is this a hub trip (one end at the hub) or a city to city trip
        if rng.random() < params["hub_trip_share"]:
            # pick which city, then whether the trip is to or from the hub (50/50)
            city = rng.choice(cities)
            if rng.random() < 0.5:
                origin, destination = "HUB", city
            else:
                origin, destination = city, "HUB"
        else:
            # pick two different cities
            pair = rng.choice(cities, size=2, replace=False)
            origin, destination = pair[0], pair[1]

        # --- booking ---
        # pre-booked (known at start of day) or on-demand
        if rng.random() < params["prebooked_share"]:
            booking_type = "pre"
            booked_time = 0
        else:
            booking_type = "on_demand"
            # notice period
            notice = rng.integers(params["ondemand_notice_min_min"],
                                  params["ondemand_notice_max_min"] + 1)
            booked_time = int(max(ready_time - notice, 0))

        # group size
        n_passengers = int(rng.integers(1, params["seats"] + 1))

        rows.append({
            "origin": str(origin),
            "destination": str(destination),
            "ready_time_min": ready_time,
            "booking_type": booking_type,
            "booked_time_min": booked_time,
            "n_passengers": n_passengers,
            "max_wait_min": params["max_wait_min"],
        })

    requests = pd.DataFrame(rows)

    # sort by ready time, then number the requests 1, 2, 3, ...
    requests = requests.sort_values("ready_time_min", kind="stable").reset_index(drop=True)
    requests.insert(0, "request_id", range(1, len(requests) + 1))
    return requests


def make_all(params):
    """Build every table from one seed. Returns sites, fleet, routes, requests."""
    rng = np.random.default_rng(params["seed"])
    sites = make_sites(params, rng)
    fleet = make_fleet(sites, params, rng)
    routes = make_routes(sites, params)
    requests = make_requests(sites, params, rng)
    return sites, fleet, routes, requests


if __name__ == "__main__":
    sites, fleet, routes, requests = make_all(PARAMS)

    # --- save ---
    os.makedirs("data", exist_ok=True)
    sites.to_csv("data/sites.csv", index=False)
    fleet.to_csv("data/fleet.csv", index=False)
    routes.to_csv("data/routes.csv", index=False)
    requests.to_csv("data/requests.csv", index=False)

    # --- sanity checks ---
    site_ids = set(sites["site_id"])
    battery = PARAMS["battery_kwh"]
    min_frac = PARAMS["min_charge_frac"]

    assert (requests["origin"] != requests["destination"]).all(), "request with origin == destination"
    assert set(requests["origin"]).issubset(site_ids), "unknown origin in requests"
    assert set(requests["destination"]).issubset(site_ids), "unknown destination in requests"
    assert set(fleet["start_site"]).issubset(site_ids), "unknown start_site in fleet"

    assert (requests["booked_time_min"] >= 0).all()
    assert (requests["booked_time_min"] <= requests["ready_time_min"]).all()
    assert (requests["ready_time_min"] <= PARAMS["day_length_min"]).all()

    assert (fleet["start_charge"] * fleet["battery_kwh"] >= min_frac * battery).all()
    assert routes["energy_kwh"].max() < (1 - min_frac) * battery, "a route needs more than the usable battery"

    # --- summary ---
    print("sites:   ", len(sites), "rows |",
          (sites["site_type"] == "city").sum(), "cities, total pads", sites["n_pads"].sum())
    print("fleet:   ", len(fleet), "rows |",
          (fleet["start_site"] == "HUB").sum(), "at hub, start charge",
          fleet["start_charge"].min(), "to", fleet["start_charge"].max())
    print("routes:  ", len(routes), "rows |",
          "distance", routes["distance_km"].min(), "to", routes["distance_km"].max(), "km,",
          "max energy", routes["energy_kwh"].max(), "kWh")
    print("requests:", len(requests), "rows |",
          (requests["booking_type"] == "pre").sum(), "pre-booked,",
          ((requests["origin"] == "HUB") | (requests["destination"] == "HUB")).sum(), "hub trips")
    print("All sanity checks passed. CSVs written to data/")
