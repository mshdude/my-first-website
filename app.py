import os
import json
import glob
import base64
from datetime import datetime, timedelta
import pytz
import requests
from flask import Flask, render_template, request, redirect, url_for, session, send_from_directory
import logging

logging.basicConfig(level=logging.INFO)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD")
DATA_FILE = "status_data.json"
UK_TZ = pytz.timezone("Europe/London")

# Optional GitHub persistence settings (set in Render Environment Variables)
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPO", "").strip()

STATUS_MODES = {
    "open": ("Open", "#16a34a"),                                             
    "open_winch": ("Open - winch only", "#16a34a"),                          
    "open_xc": ("Open for cross country", "#16a34a"),                        
    "weather_hold": ("Weather Hold - Awaiting Clearance", "#eab308"),        
    "delayed": ("Delayed start", "#d97706"),                                 
    "finished_early": ("Finished early", "#dc2626"),                         
    "closed_notice": ("Closed until further notice", "#dc2626"),             
    "closed": ("Closed", "#dc2626"),
    "custom": ("Custom", "#475569")
}
TOMORROW_MODES = {
    "planned_open": ("Planned Open", "#16a34a"),
    "likely_open": ("Likely Open", "#65a30d"),
    "weather_dependent": ("Weather Dependent", "#eab308"),
    "decision_pending": ("Decision Pending", "#d97706"),
    "cancelled": ("Tomorrow's Flying Cancelled", "#dc2626"),
    "planned_closed": ("Planned Closed", "#dc2626")
}

def github_load():
    if not (GITHUB_TOKEN and GITHUB_REPO):
        return None
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{DATA_FILE}"
    headers = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github.v3+json"}
    try:
        r = requests.get(url, headers=headers, timeout=5)
        if r.status_code == 200:
            content = base64.b64decode(r.json()["content"]).decode("utf-8")
            return json.loads(content)
    except Exception as e:
        logging.exception(e)
    return None

def github_save(data):
    if not (GITHUB_TOKEN and GITHUB_REPO):
        return
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{DATA_FILE}"
    headers = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github.v3+json"}
    try:
        sha = None
        r_get = requests.get(url, headers=headers, timeout=5)
        if r_get.status_code == 200:
            sha = r_get.json().get("sha")
        encoded = base64.b64encode(json.dumps(data, indent=2).encode("utf-8")).decode("utf-8")
        payload = {
            "message": "Update airfield status via web panel",
            "content": encoded
        }
        if sha:
            payload["sha"] = sha
        requests.put(url, headers=headers, json=payload, timeout=5)
    except Exception as e:
        logging.exception(e)

def rollover_new_day(data):
    now_uk = datetime.now(UK_TZ)

    tom = data.get("tomorrow", {})
    tom_status = tom.get("status", "Not yet published")

    if tom_status in ["Planned Open", "Likely Open"]:
        current_status = "Open"
        current_color = "#16a34a"
        current_message = tom.get("message", "")

    elif tom_status in ["Tomorrow's Flying Cancelled", "Planned Closed"]:
        current_status = "Closed"
        current_color = "#dc2626"
        current_message = tom.get("message", "")

    else:
        current_status = "No admin update yet"
        current_color = "#475569"
        current_message = "Awaiting today's flying decision."

    # Preserve the last admin update timestamp
    last_admin_update = tom.get("updated_at", "")

    data["current"] = {
        "status": current_status,
        "color": current_color,
        "message": current_message,
        "updated_at": last_admin_update,
        "iso_time": now_uk.isoformat(),
        "operating_date": now_uk.strftime("%Y-%m-%d")
    }

    data["tomorrow"] = {
        "status": "Not yet published",
        "color": "#475569",
        "message": "",
        "updated_at": ""
    }

    return data

def load_data():
    now_uk = datetime.now(UK_TZ)

    data = github_load()

    if not data and os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r") as f:
                data = json.load(f)
        except Exception:
            data = None

    if not data:
        data = {
            "current": {
                "status": "No admin update yet",
                "color": "#475569",
                "message": "Awaiting today's flying decision.",
                "updated_at": "",
                "iso_time": now_uk.isoformat(),
                "operating_date": now_uk.strftime("%Y-%m-%d")
            },
            "tomorrow": {
                "status": "Not yet published",
                "color": "#475569",
                "message": "",
                "updated_at": now_uk.strftime("%a %d %b %Y at %H:%M")
            },
            "history": []
        }

    today_str = now_uk.strftime("%Y-%m-%d")

    if data.get("current", {}).get("operating_date") != today_str:
        data = rollover_new_day(data)
        save_data(data)

    today_5pm = now_uk.replace(
        hour=17,
        minute=0,
        second=0,
        microsecond=0
    )

    last_iso = data.get("current", {}).get("iso_time", "")

    try:
        last_dt = datetime.fromisoformat(last_iso)
    except Exception:
        last_dt = now_uk - timedelta(days=1)

    if now_uk >= today_5pm and last_dt < today_5pm:

        if data["current"].get("status") != "Closed":

            data["current"]["status"] = "Closed"
            data["current"]["color"] = "#dc2626"
            data["current"]["message"] = (
                "Flying operations concluded for the day."
            )

            # IMPORTANT:
            # do NOT touch updated_at

            data["current"]["iso_time"] = today_5pm.isoformat()

            data["history"].insert(0, {
                "status": "Closed",
                "color": "#dc2626",
                "message": "Automatic 5:00 PM daily closure.",
                "timestamp": today_5pm.strftime("%a %d %b %Y at %H:%M"),
                "iso_time": today_5pm.isoformat()
            })

            save_data(data)

        if "tomorrow" not in data:
            data["tomorrow"] = {
                "status": "Not yet published",
                "color": "#475569",
                "message": "",
                "updated_at": now_uk.strftime("%a %d %b %Y at %H:%M")
            }

    return data
    
def save_data(data):
    cutoff = datetime.now(UK_TZ) - timedelta(days=14)
    filtered_history = []
    for entry in data.get("history", []):
        try:
            if datetime.fromisoformat(entry["iso_time"]) >= cutoff:
                filtered_history.append(entry)
        except Exception:
            continue
    data["history"] = filtered_history

    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=2)
    github_save(data)

def get_weather_summary():
    try:
        url = (
            "https://api.open-meteo.com/v1/forecast"
            "?latitude=50.91"
            "&longitude=-0.45"
            "&current=temperature_2m,cloud_cover,precipitation,wind_speed_10m,wind_direction_10m"
        )

        r = requests.get(url, timeout=3)
        r.raise_for_status()

        c = r.json().get("current", {})

        wind_kt = round(c.get("wind_speed_10m", 0))
        wind_dir = round(c.get("wind_direction_10m", 0))
        temp = round(c.get("temperature_2m", 0))
        clouds = round(c.get("cloud_cover", 0))
        rain = c.get("precipitation", 0)

        if rain > 0.2:
            outlook = (
                "Precipitation detected at Parham. "
                "Visibility and launch operations may be affected."
            )
        elif wind_kt > 22:
            outlook = (
                f"Strong winds ({wind_kt} kt). "
                "Ground handling may be difficult."
            )
        elif (290 <= wind_dir <= 360 or 0 <= wind_dir <= 40) and wind_kt >= 10:
            outlook = (
                f"Northerly airflow ({wind_dir}° at {wind_kt} kt). "
                "Favourable ridge conditions."
            )
        elif wind_kt < 8:
            outlook = (
                f"Light winds ({wind_kt} kt). "
                "Thermal-dependent soaring."
            )
        else:
            outlook = (
                f"Moderate breeze from {wind_dir}° "
                f"at {wind_kt} kt."
            )

        return (
            f"{temp}°C • "
            f"Wind {wind_kt} kt from {wind_dir}° • "
            f"{outlook}"
        )

    except Exception:
        return None

@app.route('/background.jpg')
def background_image():
    for pattern in [
        'background.jpg',
        'background.JPG',
        'background.jpeg',
        'background.JPEG',
        'background.png',
        'background.PNG'
    ]:
        matches = glob.glob(pattern)

        if matches:
            return send_from_directory('.', matches[0])

    return "Image not found", 404
        
@app.route('/', methods=['GET', 'POST'])
def home():
    data = load_data()
    login_error = None

    if request.method == 'POST':
        entered_pw = request.form.get('password')
        if entered_pw == ADMIN_PASSWORD:
            session['is_admin'] = True
            return redirect(url_for('admin'))
        else:
            login_error = "Incorrect password."

    weather_brief = get_weather_summary()
    return render_template(
    'index.html',
    page="public",
    state=data["current"],
    tomorrow=data["tomorrow"],
    today_label=datetime.now(UK_TZ).strftime("%A %d %B %Y"),
    tomorrow_label=(datetime.now(UK_TZ) + timedelta(days=1)).strftime("Tomorrow (%d/%m/%y)"),
    weather=weather_brief,
    error=login_error
    )

@app.route('/admin', methods=['GET', 'POST'])
def admin():
    if not session.get('is_admin'):
        return redirect(url_for('home'))

    data = load_data()

    if request.method == 'POST':
        mode_key = request.form.get('status_choice')
        custom_msg = request.form.get('message', '').strip()

        tomorrow_key = request.form.get('tomorrow_status')
        tomorrow_msg = request.form.get('tomorrow_message', '').strip()
        title, color = STATUS_MODES.get(mode_key, ("Open", "#16a34a"))
        if mode_key == "custom":
            custom_status = request.form.get("custom_status", "").strip()

            if custom_status:
                title = custom_status

        now_uk = datetime.now(UK_TZ)
        formatted_time = now_uk.strftime("%a %d %b %Y at %H:%M")

        new_status = {
            "status": title,
            "color": color,
            "message": custom_msg,
            "updated_at": formatted_time,
            "iso_time": now_uk.isoformat(),
            "operating_date": now_uk.strftime("%Y-%m-%d")
            }

        data["current"] = new_status
        tom_title, tom_color = TOMORROW_MODES.get(
            tomorrow_key,
            ("Decision Pending", "#d97706")
        )

        data["tomorrow"] = {
            "status": tom_title,
            "color": tom_color,
            "message": tomorrow_msg,
            "updated_at": formatted_time
        }
        data["history"].insert(0, {
            "status": title,
            "color": color,
            "message": custom_msg,
            "timestamp": formatted_time,
            "iso_time": now_uk.isoformat()
        })

        save_data(data)
        # Lock session and return straight to the live public page
        session.pop('is_admin', None)
        return redirect(url_for('home'))

    return render_template(
        'index.html',
        page="admin",
        state=data["current"],
        tomorrow=data["tomorrow"],
        history=data["history"],
        modes=STATUS_MODES
    )

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
