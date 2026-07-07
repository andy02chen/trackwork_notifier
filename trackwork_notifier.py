import os
import sys
import argparse
from datetime import datetime
from dotenv import load_dotenv
from zoneinfo import ZoneInfo
import requests

load_dotenv()
API_KEY = os.environ.get("TFNSW_API_KEY")
ORIGIN_STOP_ID = os.environ.get("ORIGIN_STOP_ID")
DEST_STOP_ID = os.environ.get("DEST_STOP_ID")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC")

TRIP_URL = "https://api.transport.nsw.gov.au/v1/tp/trip"
STOPFINDER_URL = "https://api.transport.nsw.gov.au/v1/tp/stop_finder"

SYDNEY_TZ = ZoneInfo("Australia/Sydney")

# ----------------------------------------------------------------------
# CONFIG - fill these in, or set as environment variables of the same name
# ----------------------------------------------------------------------
load_dotenv()
API_KEY = os.environ.get("TFNSW_API_KEY")
ORIGIN_STOP_ID = os.environ.get("ORIGIN_STOP_ID")
DEST_STOP_ID = os.environ.get("DEST_STOP_ID")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC")

TRIP_URL = "https://api.transport.nsw.gov.au/v1/tp/trip"
STOPFINDER_URL = "https://api.transport.nsw.gov.au/v1/tp/stop_finder"


def is_near_target_time(target_hour: int, target_minute: int, window_minutes: int = 20) -> bool:
    """
    Returns True if the current time in Sydney is within `window_minutes`
    of target_hour:target_minute. Used so that scheduled runs (e.g. from
    GitHub Actions, where cron is UTC and can drift a few minutes) only
    actually notify around the intended local time, regardless of
    daylight saving.
    """
    now = datetime.now(SYDNEY_TZ)
    target = now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
    diff_minutes = abs((now - target).total_seconds()) / 60
    return diff_minutes <= window_minutes
 
 
def api_headers():
    return {
        "Authorization": f"apikey {API_KEY}",
        "Accept": "application/json",
    }


def find_stop(name: str):
    """Look up stop IDs by station name. Run this once to find your IDs."""
    params = {
        "outputFormat": "rapidJSON",
        "type_sf": "any",
        "name_sf": name,
        "TfNSWSF": "true",
    }
    resp = requests.get(STOPFINDER_URL, headers=api_headers(), params=params, timeout=15)
    if not resp.ok:
        print(f"HTTP {resp.status_code} error from TfNSW API:")
        print(resp.text)
        resp.raise_for_status()
    data = resp.json()
    locations = data.get("locations", [])
    if not locations:
        print(f"No matches found for '{name}'")
        return
    print(f"Matches for '{name}':")
    for loc in locations:
        print(f"  id={loc.get('id')}  name={loc.get('name')}  type={loc.get('type')}")


def get_trip_alerts():
    """
    Query the trip planner for the next few journeys between the two
    stops, right now, and return a list of human-readable alert strings
    found on any leg of any journey.
    """
    now = datetime.now()
    params = {
        "outputFormat": "rapidJSON",
        "coordOutputFormat": "EPSG:4326",
        "depArrMacro": "dep",
        "itdDate": now.strftime("%Y%m%d"),
        "itdTime": now.strftime("%H%M"),
        "type_origin": "any",
        "name_origin": ORIGIN_STOP_ID,
        "type_destination": "any",
        "name_destination": DEST_STOP_ID,
        "calcNumberOfTrips": 4,
        "TfNSWTR": "true",
    }
    resp = requests.get(TRIP_URL, headers=api_headers(), params=params, timeout=20)
    if not resp.ok:
        print(f"HTTP {resp.status_code} error from TfNSW API:")
        print(resp.text)
        resp.raise_for_status()
    data = resp.json()

    alerts = []
    for journey in data.get("journeys", []):
        for leg in journey.get("legs", []):
            transportation = leg.get("transportation", {})
            line_name = transportation.get("disassembledName") or transportation.get("name", "Unknown service")

            for info in leg.get("infos", []):
                subtitle = info.get("subtitle") or info.get("title") or "Service alert"
                priority = info.get("priority", "")
                alerts.append(f"[{line_name}] {subtitle}" + (f" (priority: {priority})" if priority else ""))

            # Also flag legs explicitly marked as a replacement bus service
            product_class = transportation.get("product", {}).get("class")
            if product_class == 11:  # 11 = replacement bus in TfNSW's product classes
                alerts.append(f"[{line_name}] Running as a replacement bus service")

    # De-duplicate while preserving order
    seen = set()
    unique_alerts = []
    for a in alerts:
        if a not in seen:
            seen.add(a)
            unique_alerts.append(a)
    return unique_alerts


def send_notification(message: str, title: str = "Trackwork / Delay Alert"):
    requests.post(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers={"Title": title, "Priority": "high", "Tags": "warning"},
        timeout=10,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--find-stop", metavar="NAME", help="Look up stop IDs by station name and exit")
    parser.add_argument("--debug", action="store_true", help="Print raw alerts found without sending a notification")
    parser.add_argument("--simulate", action="store_true",
                         help="Skip the TfNSW API and pretend a delay was found, to test notification delivery end-to-end")
    parser.add_argument("--scheduled", action="store_true",
                         help="Only proceed if current Sydney time is near --target-time (used by GitHub Actions "
                              "so an off-schedule or drifted cron trigger doesn't send a notification at the wrong time)")
    parser.add_argument("--target-time", default="17:30",
                         help="HH:MM in Sydney time that --scheduled checks against (default 17:30)")
    parser.add_argument("--window-minutes", type=int, default=20,
                         help="How many minutes either side of --target-time counts as 'near' (default 20)")
    args = parser.parse_args()

    if args.find_stop:
        if not API_KEY:
            sys.exit("Set TFNSW_API_KEY first (in .env or as an environment variable).")
        find_stop(args.find_stop)
        return

    if args.scheduled:
        target_hour, target_minute = (int(x) for x in args.target_time.split(":"))
        if not is_near_target_time(target_hour, target_minute, args.window_minutes):
            print(f"Not within {args.window_minutes} min of {args.target_time} Sydney time, skipping this run.")
            return

    if args.simulate:
        alerts = ["[T1 North Shore Line] TEST ALERT - simulated trackwork between your stations"]
    else:
        if not API_KEY:
            sys.exit("Set TFNSW_API_KEY first (in .env or as an environment variable).")
        if not ORIGIN_STOP_ID or not DEST_STOP_ID:
            sys.exit("Set ORIGIN_STOP_ID / DEST_STOP_ID first (use --find-stop to look them up).")
        alerts = get_trip_alerts()

    if not alerts:
        print("No alerts found. All clear.")
        return

    message = "\n".join(alerts)
    print("Alerts found:\n" + message)

    if args.debug:
        print("\n(--debug set, not sending notification)")
        return

    if not NTFY_TOPIC:
        print("\nNTFY_TOPIC not set, skipping notification.")
        return

    send_notification(message)
    print("\nNotification sent.")


if __name__ == "__main__":
    main()