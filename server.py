import atexit
import os
import sys
import time
from collections import defaultdict, deque
from threading import Lock
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from flask_restful import Api, Resource

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SEARCH_ENGINE_DIR = os.path.join(BASE_DIR, 'search_engine')
for path in (BASE_DIR, SEARCH_ENGINE_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from search_engine.Database import (
    authenticate_user,
    create_user,
    get_analytics_summary,
    get_catalog_facets,
    get_user_by_id,
    get_user_watchlist_map,
    get_user_watchlist_movies,
    log_click_event,
    log_search_event,
    save_feedback,
    set_watchlist_status,
)
from search_engine.models.BertModel import get_active_model_name, is_model_ready, warmup_model
from search_engine.Search import find_similar_with_metadata, search_with_metadata
from search_engine.utils.autoComplete import getSuggestions, saveAutoCompleteIndex, saveQuery
from search_engine.utils.watch_links import SUPPORTED_WATCH_COUNTRIES

warmup_model()
print("search engine loaded")

atexit.register(saveAutoCompleteIndex)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "reelscout-dev-secret-change-in-production")
app.config['TEMPLATES_AUTO_RELOAD'] = True
api = Api(app)

# Lightweight sliding-window rate limiter for API endpoints (60 req/min per IP)
_rate_buckets = defaultdict(deque)
_rate_lock = Lock()
_RATE_LIMIT = int(os.environ.get("API_RATE_LIMIT_PER_MIN", "120"))


def _check_rate_limit():
    ip = request.remote_addr or "local"
    now = time.monotonic()
    with _rate_lock:
        bucket = _rate_buckets[ip]
        while bucket and now - bucket[0] > 60.0:
            bucket.popleft()
        if len(bucket) >= _RATE_LIMIT:
            return False
        bucket.append(now)
        return True


def _get_current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    user = get_user_by_id(uid)
    if not user:
        session.pop("user_id", None)
    return user


def _get_watch_country():
    c = (request.args.get("country") or request.form.get("country") or session.get("watch_country") or "US").upper()
    valid_codes = {code for code, _ in SUPPORTED_WATCH_COUNTRIES}
    if c not in valid_codes:
        c = "US"
    if "country" in request.args or "country" in request.form:
        session["watch_country"] = c
    return c


@app.context_processor
def inject_globals():
    return {
        "current_user": _get_current_user(),
        "watch_country": session.get("watch_country", "US"),
        "watch_countries": SUPPORTED_WATCH_COUNTRIES,
        "catalog_facets": get_catalog_facets(),
    }


class AutocompleteEmpty(Resource):
    def get(self):
        return {"data": []}


class AutocompleteResource(Resource):
    def get(self, query):
        return {"data": getSuggestions(query)}

    def post(self, query):
        saveQuery(query.replace("-", " "))
        return {"data": "saved"}


api.add_resource(AutocompleteEmpty, "/autocomplete/")
api.add_resource(AutocompleteResource, "/autocomplete/<string:query>")


@app.route("/")
def home():
    return render_template("home.html")


@app.route("/health")
def health():
    facets = get_catalog_facets()
    return jsonify({
        "status": "ok",
        "engine": "ReelScout",
        "model": get_active_model_name(),
        "semantic_ready": is_model_ready(),
        "total_movies": facets["total_movies"],
    })


def _parse_search_params(source):
    query = source.get('q')
    if query is None:
        query = source.get('search_box', '')
    search_type = source.get('type') or source.get('select_box', 'h')
    era = source.get('era', 'all')
    language = source.get('lang', 'all')
    genre = source.get('genre', 'all')
    sort_by = source.get('sort', 'relevance')
    hide_watched = source.get('hide_watched') in ('1', 'true', 'on', 'yes')
    try:
        max_runtime = int(source.get('max_runtime') or 0)
    except ValueError:
        max_runtime = 0
    try:
        min_rating = float(source.get('min_rating') or 0.0)
    except ValueError:
        min_rating = 0.0
    return {
        "query": query,
        "search_type": search_type,
        "era": era,
        "language": language,
        "genre": genre,
        "max_runtime": max_runtime,
        "min_rating": min_rating,
        "sort_by": sort_by,
        "hide_watched": hide_watched,
    }


@app.route("/api/search")
def api_search():
    if not _check_rate_limit():
        return jsonify({"error": "Rate limit exceeded. Try again in a minute."}), 429

    start = time.perf_counter()
    params = _parse_search_params(request.args)
    country = _get_watch_country()
    user = _get_current_user()
    exclude_ids = None
    if user and params["hide_watched"]:
        wmap = get_user_watchlist_map(user["id"])
        exclude_ids = {mid for mid, st in wmap.items() if st == "watched"}

    outcome = search_with_metadata(
        query=params["query"],
        searchType=params["search_type"],
        era=params["era"],
        language=params["language"],
        genre=params["genre"],
        max_runtime=params["max_runtime"],
        min_rating=params["min_rating"],
        sort_by=params["sort_by"],
        country=country,
        exclude_ids=exclude_ids,
    )
    took = round(time.perf_counter() - start, 3)

    if params["query"].strip():
        log_search_event(
            params["query"],
            outcome["mode"],
            era=outcome["era"],
            language=outcome["language"],
            genre=outcome["genre"],
            results_count=len(outcome["results"]),
        )

    return jsonify({
        "query": params["query"].strip(),
        "mode": outcome["mode"],
        "era": outcome["era"],
        "language": outcome["language"],
        "genre": outcome["genre"],
        "sort_by": outcome["sort_by"],
        "country": country,
        "took": took,
        "count": len(outcome["results"]),
        "corrections": outcome["corrections"],
        "results": outcome["results"],
    })


@app.route("/Search", methods=["POST", "GET"])
def Search():
    start = time.perf_counter()
    if request.method == 'GET':
        if request.args.get('q') is None and request.args.get('search_box') is None:
            return redirect('/')
        params = _parse_search_params(request.args)
    else:
        params = _parse_search_params(request.form)

    country = _get_watch_country()
    user = _get_current_user()
    watchlist_map = get_user_watchlist_map(user["id"]) if user else {}
    exclude_ids = {mid for mid, st in watchlist_map.items() if st == "watched"} if params["hide_watched"] else None

    outcome = search_with_metadata(
        query=params["query"],
        searchType=params["search_type"],
        era=params["era"],
        language=params["language"],
        genre=params["genre"],
        max_runtime=params["max_runtime"],
        min_rating=params["min_rating"],
        sort_by=params["sort_by"],
        country=country,
        exclude_ids=exclude_ids,
    )
    time_taken = round(time.perf_counter() - start, 3)

    if params["query"].strip():
        log_search_event(
            params["query"],
            outcome["mode"],
            era=outcome["era"],
            language=outcome["language"],
            genre=outcome["genre"],
            results_count=len(outcome["results"]),
        )

    return render_template(
        'search.html',
        docs=outcome["results"],
        took=time_taken,
        query=params["query"].strip(),
        search_type=outcome["mode_code"],
        mode=outcome["mode"],
        era=outcome["era"],
        language=outcome["language"],
        genre=outcome["genre"],
        max_runtime=outcome["max_runtime"],
        min_rating=outcome["min_rating"],
        sort_by=outcome["sort_by"],
        hide_watched=params["hide_watched"],
        corrections=outcome["corrections"],
        exact_phrase=outcome["exact_phrase"],
        excluded_terms=outcome["excluded_terms"],
        watchlist_map=watchlist_map,
    )


@app.route("/similar/<string:movie_id>")
def similar_movies_page(movie_id):
    country = _get_watch_country()
    data = find_similar_with_metadata(movie_id, country=country, limit=12)
    if not data:
        return redirect('/')
    user = _get_current_user()
    watchlist_map = get_user_watchlist_map(user["id"]) if user else {}
    return render_template(
        "similar.html",
        anchor=data["anchor"],
        docs=data["results"],
        watchlist_map=watchlist_map,
    )


@app.route("/api/similar/<string:movie_id>")
def api_similar_movies(movie_id):
    if not _check_rate_limit():
        return jsonify({"error": "Rate limit exceeded."}), 429
    country = _get_watch_country()
    data = find_similar_with_metadata(movie_id, country=country, limit=12)
    if not data:
        return jsonify({"error": "Movie not found"}), 404
    return jsonify(data)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        user, err = create_user(
            request.form.get("username"),
            request.form.get("email"),
            request.form.get("password"),
        )
        if err:
            return render_template("auth.html", mode="register", error=err)
        session["user_id"] = user["id"]
        return redirect(url_for("watchlist_page"))
    return render_template("auth.html", mode="register", error=None)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = authenticate_user(
            request.form.get("identifier"),
            request.form.get("password"),
        )
        if not user:
            return render_template("auth.html", mode="login", error="Invalid username/email or password.")
        session["user_id"] = user["id"]
        return redirect(request.args.get("next") or url_for("home"))
    return render_template("auth.html", mode="login", error=None)


@app.route("/logout")
def logout():
    session.pop("user_id", None)
    return redirect(url_for("home"))


@app.route("/watchlist")
def watchlist_page():
    user = _get_current_user()
    if not user:
        return redirect(url_for("login", next="/watchlist"))
    tab = request.args.get("status", "all")
    movies = get_user_watchlist_movies(user["id"], status=tab if tab in ("want", "watched") else None)
    watchlist_map = {str(m["_id"]): m.get("watchlist_status", "want") for m in movies}
    return render_template("watchlist.html", docs=movies, active_tab=tab, watchlist_map=watchlist_map)


@app.route("/api/watchlist", methods=["POST"])
def api_watchlist():
    user = _get_current_user()
    if not user:
        return jsonify({"error": "Sign in required"}), 401
    payload = request.get_json(silent=True) or {}
    movie_id = payload.get("movie_id")
    status = payload.get("status", "want")
    if not movie_id or status not in ("want", "watched", "remove"):
        return jsonify({"error": "Invalid movie_id or status"}), 400
    saved = set_watchlist_status(user["id"], movie_id, status)
    return jsonify({"ok": True, "movie_id": str(movie_id), "status": saved})


@app.route("/api/click", methods=["POST"])
def api_click():
    payload = request.get_json(silent=True) or {}
    movie_id = payload.get("movie_id")
    query = payload.get("query", "")
    if movie_id:
        log_click_event(movie_id, query=query)
    return jsonify({"ok": True})


@app.route("/insights")
def insights_page():
    summary = get_analytics_summary()
    return render_template("insights.html", summary=summary)


@app.route("/api/analytics")
def api_analytics():
    return jsonify(get_analytics_summary())


@app.route("/Feedback", methods=["GET", "POST"])
def Feedback():
    feedback_fields = ("firstname", "lastname", "mailid", "subject")
    if request.method == "POST" and any(k in request.form for k in feedback_fields):
        firstname = request.form.get("firstname", "").strip()
        lastname = request.form.get("lastname", "").strip()
        mailid = request.form.get("mailid", "").strip()
        country = request.form.get("country", "").strip()
        subject = request.form.get("subject", "").strip()
        if any((firstname, lastname, mailid, subject)):
            save_feedback(firstname, lastname, mailid, country, subject)
            return render_template("feedback.html", submitted=True, error=None)
        return render_template(
            "feedback.html",
            submitted=False,
            error="Please fill in at least one field before submitting.",
        )

    return render_template("feedback.html", submitted=False, error=None)


if __name__ == '__main__':
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    if debug:
        app.run(host=host, port=port, debug=True, use_reloader=False)
    else:
        from waitress import serve
        print(f"Serving ReelScout via Waitress WSGI on http://{host}:{port}")
        serve(app, host=host, port=port, threads=8)
