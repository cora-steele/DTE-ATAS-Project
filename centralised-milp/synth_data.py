"""Synthetic data generator for the eVTOL scheduling project (v2).

Builds five input tables for the scheduling model and saves them to data/:
    sites.csv, fleet.csv, routes.csv, requests.csv, carbon.csv

Conventions
    - Time is integer minutes after 07:00. The operating day is minutes 0 to 720.
    - Space is a flat x/y grid in km, with the hub at (0, 0).
    - The HUB is the airport; C1, C2, ... are city vertiports (not airports of their own).
    - All randomness comes from one generator, rng, passed into each function.

Demand
    - a pre-booked schedule for the whole day: a fixed number of requests, all known at 07:00
    - plus random same-day requests on top: how many is random (Poisson), each booked
      0 to 30 min before it wants to leave (0 = "I want to go now")
    - one service class for everyone: same maximum wait, same cost per waiting minute
    - direction: mostly random, with a mild time-of-day split (a few more airport -> city
      trips around the morning peak, a few more city -> airport around the evening peak)

Run it with:  python synth_data.py
"""

import os

import numpy as np
import pandas as pd


PARAMS = {
    "seed": 42,

    # --- sites ---
    "n_cities": 4,                 # plus 1 hub (the airport), so 5 vertiports
    "city_xy_range_km": 30,        # city x and y each drawn from -30 to 30
    "hub_pads": 3,
    "hub_chargers": 4,
    "hub_stands": 8,               # parking stands (assumption, not measured)
    "city_pads_min": 1,            # city pads, either 1 or 2
    "city_pads_max": 2,
    "city_chargers_per_pad": 1,
    "city_stands": 3,              # parking stands (assumption, not measured)

    # --- fleet ---
    "n_aircraft": 6,
    "n_at_hub": 3,                 # 3 at hub, 3 spread between cities
    "battery_kwh": 150,
    "start_charge_min": 0.6,       # fraction of battery
    "start_charge_max": 0.9,
    "min_charge_frac": 0.10,
    "seats": 1,                    # one passenger per aircraft (1-seat vehicle)

    # --- flight physics ---
    "cruise_speed_kmh": 240,
    "hover_kw": 360,
    "cruise_kw": 120,
    "t_taxi_min": 1,
    "t_vert_min": 1,
    "turnaround_min": 10,
    "reserve_cruise_min": 20,      # safety reserve: 20 min of cruise + reaching the nearest other site

    # --- charging (assumptions until we have charger / vehicle specs) ---
    "charger_kw": 300,             # full power up to taper_start_frac
    "taper_start_frac": 0.80,      # above 80% the power drops linearly ...
    "charger_tail_kw": 90,         # ... to this at 100%
    "charge_efficiency": 0.92,     # battery kWh / grid kWh

    # --- demand ---
    "day_length_min": 720,         # 07:00 to 19:00
    "prebooked_per_aircraft": 6,   # pre-booked schedule: fixed count, all known at 07:00
    "sameday_per_aircraft": 4,     # same-day requests on top: Poisson with this mean per aircraft
    "sameday_notice_min_min": 0,   # same-day notice: random whole minutes from 0 (go now) ...
    "sameday_notice_max_min": 30,  # ... to 30
    "peak_times_min": [90, 600],   # 08:30 and 17:00
    "peak_sd_min": 45,
    "peak_share": [0.35, 0.35],    # the other 0.30 are spread evenly across the day
    "hub_trip_share": 0.8,         # trips with one end at the hub (airport)
    # share of hub trips that go hub -> city, for [morning peak, evening peak, background].
    # 0.5 would be fully random; 0.6 / 0.4 is a mild time-of-day split.
    "hub_to_city_share": [0.6, 0.4, 0.5],

    # --- service (one class for everyone) ---
    "max_wait_min": 15,
    "wait_weight": 1.0,            # cost per waiting minute
    "decline_penalty": 60.0,       # cost of declining a request, in waiting-minutes (assumption)

    # --- carbon ---
    # grid intensity (kg CO2 / kWh) for hours 07, 08, ..., 19.
    # PLACEHOLDER profile (solar-heavy shape), not real data: replace data/carbon.csv with a real profile.
    "carbon_kg_per_kwh": [0.22, 0.21, 0.19, 0.16, 0.13, 0.11, 0.10, 0.11, 0.13, 0.17, 0.22, 0.26, 0.27],
    "carbon_source": "placeholder",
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
    n_stands = [params["hub_stands"]]

    for i in range(n_cities):
        # city location: x and y each anywhere from -r to r km, all equally likely
        x = rng.uniform(-r, r)
        y = rng.uniform(-r, r)

        # number of landing pads at this city: a whole number from city_pads_min to city_pads_max
        pads = rng.integers(params["city_pads_min"], params["city_pads_max"] + 1)

        site_id.append("C" + str(i + 1))
        site_type.append("city")
        x_km.append(round(x, 2))
        y_km.append(round(y, 2))
        n_pads.append(int(pads))
        n_chargers.append(int(pads * params["city_chargers_per_pad"]))
        n_stands.append(params["city_stands"])

    sites = pd.DataFrame({
        "site_id": site_id,
        "site_type": site_type,
        "x_km": x_km,
        "y_km": y_km,
        "n_pads": n_pads,
        "n_chargers": n_chargers,
        "n_stands": n_stands,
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


def draw_trip(cities, params, rng):
    """Draw one request's ready time, origin and destination."""
    day = params["day_length_min"]

    # --- ready time ---
    # pick which group this request belongs to (0 = morning peak, 1 = evening peak, 2 = background)
    background_share = 1 - sum(params["peak_share"])
    group_probs = params["peak_share"] + [background_share]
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
        # pick which city, then whether the trip is to or from the hub;
        # the split depends mildly on the time of day (see hub_to_city_share)
        city = rng.choice(cities)
        if rng.random() < params["hub_to_city_share"][group]:
            origin, destination = "HUB", city
        else:
            origin, destination = city, "HUB"
    else:
        # pick two different cities
        pair = rng.choice(cities, size=2, replace=False)
        origin, destination = pair[0], pair[1]
    return ready_time, str(origin), str(destination)


def make_requests(sites, params, rng):
    """One row per passenger request (one request = one person = one flight).

    pre-booked: exactly prebooked_per_aircraft * n_aircraft requests, booked at minute 0
    same-day:   a Poisson number with mean sameday_per_aircraft * n_aircraft, booked
                0 to 30 min before their ready time
    """
    cities = list(sites.loc[sites["site_type"] == "city", "site_id"])
    n_pre = params["prebooked_per_aircraft"] * params["n_aircraft"]
    n_same = int(rng.poisson(params["sameday_per_aircraft"] * params["n_aircraft"]))

    rows = []
    for k in range(n_pre + n_same):
        ready_time, origin, destination = draw_trip(cities, params, rng)
        if k < n_pre:
            booking_type = "pre"
            booked_time = 0
        else:
            booking_type = "on_demand"
            # notice period: whole minutes, 0 means "I want to go now"
            notice = rng.integers(params["sameday_notice_min_min"],
                                  params["sameday_notice_max_min"] + 1)
            booked_time = int(max(ready_time - notice, 0))

        rows.append({
            "origin": origin,
            "destination": destination,
            "ready_time_min": ready_time,
            "booking_type": booking_type,
            "booked_time_min": booked_time,
            "n_passengers": 1,
            "max_wait_min": params["max_wait_min"],
        })

    requests = pd.DataFrame(rows)

    # sort by ready time, then number the requests 1, 2, 3, ...
    requests = requests.sort_values("ready_time_min", kind="stable").reset_index(drop=True)
    requests.insert(0, "request_id", range(1, len(requests) + 1))
    return requests


def make_carbon(params):
    """Grid carbon intensity by hour of day (kg CO2 per kWh). Placeholder until real data arrives."""
    hours = list(range(7, 7 + len(params["carbon_kg_per_kwh"])))
    carbon = pd.DataFrame({
        "hour": hours,
        "kg_co2_per_kwh": params["carbon_kg_per_kwh"],
        "source": params["carbon_source"],
    })
    return carbon


def make_all(params):
    """Build every table from one seed. Returns sites, fleet, routes, requests, carbon."""
    rng = np.random.default_rng(params["seed"])
    sites = make_sites(params, rng)
    fleet = make_fleet(sites, params, rng)
    routes = make_routes(sites, params)
    requests = make_requests(sites, params, rng)
    carbon = make_carbon(params)
    return sites, fleet, routes, requests, carbon


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))   # run from this folder, so data/ lands here
    sites, fleet, routes, requests, carbon = make_all(PARAMS)

    # --- save ---
    os.makedirs("data", exist_ok=True)
    sites.to_csv("data/sites.csv", index=False)
    fleet.to_csv("data/fleet.csv", index=False)
    routes.to_csv("data/routes.csv", index=False)
    requests.to_csv("data/requests.csv", index=False)
    carbon.to_csv("data/carbon.csv", index=False)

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
    assert (requests.loc[requests["booking_type"] == "pre", "booked_time_min"] == 0).all()

    assert (fleet["start_charge"] * fleet["battery_kwh"] >= min_frac * battery).all()
    assert routes["energy_kwh"].max() < (1 - min_frac) * battery, "a route needs more than the usable battery"
    assert len(carbon) == PARAMS["day_length_min"] // 60 + 1, "carbon needs one value per hour 07..19"

    # --- summary ---
    od = requests[requests["booking_type"] == "on_demand"]
    hub_out = ((requests["origin"] == "HUB")).sum()
    hub_in = ((requests["destination"] == "HUB")).sum()
    print("sites:   ", len(sites), "rows |",
          (sites["site_type"] == "city").sum(), "cities, total pads", sites["n_pads"].sum(),
          ", stands", sites["n_stands"].sum())
    print("fleet:   ", len(fleet), "rows |",
          (fleet["start_site"] == "HUB").sum(), "at hub, start charge",
          fleet["start_charge"].min(), "to", fleet["start_charge"].max())
    print("routes:  ", len(routes), "rows |",
          "distance", routes["distance_km"].min(), "to", routes["distance_km"].max(), "km,",
          "max energy", routes["energy_kwh"].max(), "kWh")
    print("requests:", len(requests), "rows |",
          (requests["booking_type"] == "pre").sum(), "pre-booked +", len(od), "same-day,",
          "same-day notice", int((od["ready_time_min"] - od["booked_time_min"]).min()), "to",
          int((od["ready_time_min"] - od["booked_time_min"]).max()), "min |",
          hub_out, "from airport,", hub_in, "to airport,", len(requests) - hub_out - hub_in, "city-city")
    print("carbon:  ", len(carbon), "rows |", carbon["kg_co2_per_kwh"].min(), "to",
          carbon["kg_co2_per_kwh"].max(), "kg CO2/kWh, source:", PARAMS["carbon_source"])
    print("All sanity checks passed. CSVs written to data/")
