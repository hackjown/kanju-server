#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看剧AI 复刻站 —— 后端
复现前端硬编码 HMAC 签名，代理上游 /v1/catalog、/v1/feed/home、/v1/playback/episodes，
并把 resolve:// 票据与 m3u8 直链解析出来给前端播放。
"""
import os, json, time, hmac, hashlib, secrets, threading, re, urllib.parse, functools, subprocess, struct, shutil

import requests
from flask import Flask, jsonify, request, send_from_directory, Response, make_response, stream_with_context

KEY = "557d0e4ae929f438da6bd84412374e6086b8af09b3fed54bf22601d5bf8c54a0"
BASES = ["https://kanju36.com", "https://kanju26.com", "https://kanju1.ai", "https://kanju13.com"]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

def _ensure_cache_seeds():
    """容器启动或首次构建时，自动从 seeds 种子目录恢复离线容灾缓存"""
    try:
        seeds_dir = os.path.join(HERE, "seeds")
        for fn in ["home.json", "bootstrap.json", "rank_hot.json"]:
            dst = os.path.join(CACHE_DIR, fn)
            src = os.path.join(seeds_dir, fn)
            if not os.path.exists(src):
                continue
            need_copy = not os.path.exists(dst)
            if not need_copy and fn == "home.json":
                try:
                    with open(dst, "r", encoding="utf-8") as f:
                        d = json.load(f)
                        if not isinstance(d, dict) or len(d.get("sections", [])) < 8:
                            need_copy = True
                except Exception:
                    need_copy = True
            if need_copy:
                import shutil
                shutil.copyfile(src, dst)
    except Exception:
        pass

_ensure_cache_seeds()

app = Flask(__name__, static_folder=os.path.join(HERE, "static"), static_url_path="/static")

# 剧场8 TV 投屏服务（原生 /v1/tv-cast/ws：配对、投屏、遥控、电视端浏览全部由本服务器处理）
try:
    import juchang8_tvcast
    juchang8_tvcast.register(app, lambda: _me())
except Exception as _e:
    print('[tvcast] 初始化失败:', _e)

# iOS App（H5Shell 壳）选服务器页与启动配置
try:
    import juchang8_appshell
    juchang8_appshell.register(app)
except Exception as _e:
    print('[appshell] 初始化失败:', _e)


@app.errorhandler(500)
def handle_500(e):
    return jsonify({"error": "server_error", "message": "服务器忙，请重试"}), 500

_sess = requests.Session()
_sess.headers.update({"User-Agent": UA})
try:
    from requests.adapters import HTTPAdapter as _HTTPAdapter
    _pool_adapter = _HTTPAdapter(pool_connections=64, pool_maxsize=64)
    _sess.mount("https://", _pool_adapter)
    _sess.mount("http://", _pool_adapter)
except Exception:
    pass
BOOT = {"base": None, "feed": None, "ts": 0}
_lock = threading.Lock()


def sign(method, path, ts, nonce):
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
    return hmac.new(KEY.encode(), msg.encode(), hashlib.sha256).hexdigest()


def signed_get(base, path, extra=None, timeout=25):
    ts = str(int(time.time() * 1000))
    nonce = secrets.token_hex(16)
    h = {
        "Accept": "application/json",
        "Origin": base,
        "Referer": base + "/",
        "x-ai-movie-timestamp": ts,
        "x-ai-movie-nonce": nonce,
        "x-ai-movie-signature": sign("GET", path, ts, nonce),
        "x-ai-movie-client-name": "web",
    }
    if extra:
        h.update(extra)
    return _sess.get(base + path, headers=h, timeout=timeout)


def clean_experience_ads(data):
    """清理上游广告：清空所有推广位、翻转推荐卡片与开屏广告"""
    if not isinstance(data, dict):
        return
    exp = data.get("app_experience") if "app_experience" in data else (data if data.get("object") == "app.experience_snapshot" else None)
    if isinstance(exp, dict):
        exp["generated_at"] = "2026-11-06T15:00:00.000Z"
        placements = exp.get("placements")
        if isinstance(placements, dict):
            # 1. 顶部轮播广告
            if "home_top_carousel" in placements and isinstance(placements["home_top_carousel"], dict):
                placements["home_top_carousel"]["items"] = []
            # 2. 播放器翻转卡片与推荐位广告
            if "player_info" in placements and isinstance(placements["player_info"], dict):
                p = placements["player_info"]
                p["enabled"] = False
                p["presentation_mode"] = "none"
                p["mobile_presentation_mode"] = "none"
                p["large_screen_presentation_mode"] = "none"
                p["items"] = []
                p["banner_items"] = []
                p["grid_items"] = []
                if isinstance(p.get("auto_flip"), dict):
                    p["auto_flip"]["enabled"] = False
            # 3. 搜索与日历页推广广告
            if "showcase_grid" in placements and isinstance(placements["showcase_grid"], dict):
                s = placements["showcase_grid"]
                s["calendar_enabled"] = False
                s["search_enabled"] = False
                s["items"] = []
            # 4. 开屏广告
            if "splash_screen" in placements and isinstance(placements["splash_screen"], dict):
                placements["splash_screen"]["items"] = []
                placements["splash_screen"]["daily_impression_limit"] = 0


def pick_base():
    """找一个当前可用的上游域名，并把匿名会话建好。"""
    with _lock:
        if BOOT["base"]:
            return BOOT["base"]
        for b in BASES:
            try:
                r = signed_get(b, "/v1/runtime/bootstrap", timeout=12)
                if r.status_code == 200:
                    b_data = r.json()
                    clean_experience_ads(b_data)
                    json.dump(b_data, open(os.path.join(CACHE_DIR, "bootstrap.json"), "w"),
                              ensure_ascii=False)
                    _sess.post(b + "/v1/users/anonymous", json={}, timeout=12,
                               headers={"Origin": b, "Referer": b + "/"})
                    BOOT["base"] = b
                    return b
            except Exception:
                continue
        return None


def api_get(path, cache_key=None, ttl=600, extra=None):
    base = pick_base()
    cf = os.path.join(CACHE_DIR, (cache_key or "x") + ".json")
    if cache_key and os.path.exists(cf) and time.time() - os.path.getmtime(cf) < ttl:
        try:
            return json.load(open(cf, encoding="utf-8")), None
        except Exception:
            pass

    def _seed_fallback():
        if path.startswith("/v1/feed/home") or cache_key == "home":
            sfp = os.path.join(HERE, "seeds", "home.json")
            if os.path.exists(sfp):
                try: return json.load(open(sfp, encoding="utf-8")), None
                except Exception: pass
        if "hot_list_key" in path or "rank" in (cache_key or ""):
            sfp = os.path.join(HERE, "seeds", "rank_hot.json")
            if os.path.exists(sfp):
                try: return json.load(open(sfp, encoding="utf-8")), None
                except Exception: pass
        if "bootstrap" in path:
            sfp = os.path.join(HERE, "seeds", "bootstrap.json")
            if os.path.exists(sfp):
                try: return json.load(open(sfp, encoding="utf-8")), None
                except Exception: pass
        return None

    if not base:
        fb = _seed_fallback()
        if fb: return fb
        return None, "上游不可达"

    try:
        r = signed_get(base, path, extra=extra)
    except Exception as e:
        fb = _seed_fallback()
        if fb: return fb
        return None, f"请求失败 {e}"

    if r.status_code != 200:
        fb = _seed_fallback()
        if fb: return fb
        return None, f"上游 {r.status_code}"

    try:
        d = r.json()
    except Exception:
        fb = _seed_fallback()
        if fb: return fb
        return None, "上游返回非 JSON"

    if cache_key:
        try:
            json.dump(d, open(cf, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass
    return d, None


# ---------------- 页面与统一 CORS 治理 ----------------
@app.after_request
def _after_request_cors_and_cache(resp):
    try:
        if "text/html" in (resp.content_type or ""):
            resp.headers["Cache-Control"] = "no-store, must-revalidate"
        
        origin = request.headers.get("Origin")
        if origin:
            # 严格镜像 Origin，避免 credentials: 'include' 下浏览器因 wildcard * 阻断 Fetch/XHR
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Access-Control-Allow-Credentials"] = "true"
            resp.headers["Vary"] = "Origin"
        elif "Access-Control-Allow-Origin" not in resp.headers:
            resp.headers["Access-Control-Allow-Origin"] = "*"
            
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS, PATCH"
        req_headers = request.headers.get("Access-Control-Request-Headers")
        if req_headers:
            resp.headers["Access-Control-Allow-Headers"] = req_headers
        elif "Access-Control-Allow-Headers" not in resp.headers:
            resp.headers["Access-Control-Allow-Headers"] = (
                "Content-Type, Authorization, x-ai-movie-site-host, x-ai-movie-midnight-access, "
                "x-ai-movie-timestamp, x-ai-movie-nonce, x-ai-movie-signature, x-ai-movie-client-name, "
                "x-ai-movie-client-version, x-ai-movie-build-version, x-ai-movie-protocol-version, "
                "X-Requested-With, Accept, Origin"
            )
    except Exception:
        pass
    return resp


@app.route("/assets/<path:path>")
def serve_assets(path):
    resp = send_from_directory(os.path.join(HERE, "static", "assets"), path)
    if path in ("movie-card-runtime-z-PWzGSL.js", "native-environment-ChodKNAD.js", "react-player-frame-B0wrAwfl.js", "midnight-sources-view.js", "main-3H4ZSkip.js"):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["CDN-Cache-Control"] = "no-store"
    else:
        resp.headers["Cache-Control"] = "no-cache, max-age=0, must-revalidate"
    return resp


@app.route("/app-bootstrap.js")
def serve_bootstrap():
    resp = send_from_directory(os.path.join(HERE, "static"), "app-bootstrap.js", mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache, max-age=0, must-revalidate"
    return resp


@app.route("/manifest.webmanifest")
def serve_manifest():
    return send_from_directory(os.path.join(HERE, "static"), "manifest.webmanifest", mimetype="application/manifest+json")


@app.route("/ai-movie-sw.js")
def serve_sw():
    resp = send_from_directory(os.path.join(HERE, "static"), "ai-movie-sw.js", mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache, max-age=0, must-revalidate"
    return resp


@app.route("/favicon.ico")
def serve_favicon():
    return send_from_directory(os.path.join(HERE, "static", "assets"), "dianyingtiantang-icon.png")


@app.route("/legacy")
@app.route("/index_legacy.html")
def page_legacy():
    return send_from_directory(os.path.join(HERE, "static"), "index_legacy.html")


@app.route("/legacy/midnight")
def page_legacy_midnight():
    return send_from_directory(os.path.join(HERE, "static"), "midnight.html")


@app.route("/legacy/download")
def page_legacy_download():
    return send_from_directory(os.path.join(HERE, "static"), "download.html")


@app.route("/legacy/tesla")
def page_legacy_tesla():
    return send_from_directory(os.path.join(HERE, "static"), "tesla.html")


@app.route("/")
@app.route("/player")
@app.route("/player/<path:p>")
@app.route("/short-drama")
@app.route("/short-drama/<path:p>")
@app.route("/midnight-theater")
@app.route("/playlists")
@app.route("/playlists/<path:p>")
@app.route("/collections/<path:p>")
@app.route("/library/<path:p>")
@app.route("/updates")
@app.route("/session/<path:p>")
def index(p=None):
    return send_from_directory(os.path.join(HERE, "static"), "index.html")


@app.route("/static/hls.min.js")
def hls():
    return send_from_directory(os.path.join(HERE, "static"), "hls.min.js")


# ---------------- 接口 ----------------
@app.route("/api/home")
def api_home():
    d, err = api_get("/v1/feed/home?scope=public&mode=preview&cards=18",
                     cache_key="home", ttl=300)
    if err:
        return jsonify({"ok": False, "error": err}), 502
    sections = []
    for s in d.get("sections", []):
        cards = []
        for c in s.get("cards", []):
            cards.append({
                "id": c.get("id"), "title": c.get("title"), "year": c.get("year"),
                "area": c.get("area"), "genres": c.get("genres", [])[:3],
                "poster": c.get("poster_url"), "backdrop": c.get("backdrop_url"),
                "kind": c.get("content_kind"), "remarks": c.get("remarks"),
                "rating": c.get("rating") or c.get("score"),
            })
        sections.append({"title": s.get("title"), "subtitle": s.get("subtitle"), "cards": cards})
    return jsonify({"ok": True, "sections": sections, "base": BOOT["base"]})


@app.route("/api/search")
def api_search():
    """搜索接口：优先调用 browse/catalog?q= 获取真实带海报大卡片，无结果兜底 suggest"""
    q = (request.args.get("q") or request.args.get("query") or "").strip()
    if not q:
        return jsonify({"ok": False, "error": "缺少关键词", "items": [], "results": []}), 400
    
    # 1. 优先调用影视库检索接口
    path = "/v1/browse/catalog?q=" + urllib.parse.quote(q) + "&limit=36&scope=public"
    d, err = api_get(path, cache_key="search_cat_" + hashlib.md5(q.encode()).hexdigest(), ttl=900)
    cards = (d.get("cards") or []) if (not err and isinstance(d, dict)) else []

    # 2. 兜底词条联想
    if not cards:
        path_s = "/v1/suggest?query=" + urllib.parse.quote(q) + "&limit=20&scope=public"
        sd, s_err = api_get(path_s, cache_key="search_sug_" + hashlib.md5(q.encode()).hexdigest(), ttl=900)
        raw = (sd.get("items") or sd.get("results") or sd.get("suggestions") or []) if (not s_err and isinstance(sd, dict)) else []
        for it in raw:
            if not isinstance(it, dict): continue
            tgt = it.get("target") or {}
            title = it.get("label") or it.get("title") or it.get("prompt")
            cid = tgt.get("variant_id") or it.get("catalog_id") or it.get("id")
            cards.append({
                "id": cid, "title": title, "poster_url": it.get("poster_url") or "",
                "remarks": it.get("subtitle") or ""
            })

    items = []
    for c in cards:
        cid = c.get("id")
        title = c.get("title")
        sub = c.get("remarks") or (f"{c.get('year')} · {c.get('area')}" if c.get("year") else "")
        poster = c.get("poster_url") or c.get("poster") or ""
        items.append({
            "id": cid, "cid": cid, "title": title,
            "label": title, "subtitle": sub, "year": c.get("year"),
            "poster": poster, "poster_url": poster,
            "remarks": c.get("remarks") or "",
            "score": c.get("rating") or c.get("score"),
            "playable": True, "is_4k": True
        })
    return jsonify({"ok": True, "q": q, "items": items, "results": items, "count": len(items)})


@app.route("/api/detail/<cid>")
def api_detail(cid):
    d, err = api_get("/v1/catalog/" + cid, cache_key="detail_" + cid[:32],
                     ttl=3600)
    if err:
        return jsonify({"ok": False, "error": err}), 502
    eps = [{"id": e.get("id"), "title": e.get("title") or e.get("name"),
            "key": e.get("key"), "number": e.get("number"),
            "index": e.get("number") or e.get("index") or e.get("episode_number") or e.get("order"),
            "token": e.get("token") or e.get("playback_token") or e.get("episode_token")}
           for e in (d.get("episodes") or [])]
    return jsonify({
        "ok": True,
        "id": d.get("id"), "title": d.get("title"), "year": d.get("year"),
        "area": d.get("area"), "genres": d.get("genres"),
        "actors": d.get("actors"), "directors": d.get("directors"),
        "poster": d.get("poster_url"), "backdrop": d.get("backdrop_url"),
        "description": d.get("description"), "remarks": d.get("remarks"),
        "progress": d.get("episode_progress_text"),
        "episode_count": d.get("episode_count"),
        "episodes": eps,
        "groups": [g.get("label") or g.get("name") for g in (d.get("playback_groups") or [])],
        "raw_episode_keys": list((d.get("episodes") or [{}])[0].keys()) if d.get("episodes") else [],
    })


def _session_extra():
    """运营者绑定的上游账号会话头（kanju_upstream.json），未绑定返回 None。"""
    try:
        conf = _upstream_conf()
    except Exception:
        return None
    h = {}
    if conf.get("cookie"):
        h["Cookie"] = conf["cookie"]
    if conf.get("authorization"):
        h["Authorization"] = conf["authorization"]
    return h or None


@app.route("/api/play/<path:token>")
def api_play(token):
    # token 是 episode 的 token（av_...），详情接口返回；直接签名请求上游
    _off = request.args.get("offset", "0")
    _lim = request.args.get("limit", "48")
    _pq = "?offset=" + urllib.parse.quote(_off) + "&limit=" + urllib.parse.quote(_lim)
    _sx = _session_extra()
    d, err = api_get("/v1/playback/episodes/" + token + _pq,
                     cache_key="pb_" + hashlib.md5((token + _pq + ("_s" if _sx else "")).encode()).hexdigest(),
                     ttl=1800, extra=_sx)
    if err:
        return jsonify({"ok": False, "error": err}), 502
    lines = []
    for ln in (d.get("line_options") or []):
        u = ln.get("url") or ""
        if u.startswith("resolve://"):
            kind = "resolve"
        elif ".m3u8" in u:
            kind = "hls"
        elif u.startswith("http") and (".mp4" in u):
            kind = "mp4"
        elif u.startswith("http"):
            kind = "page"
        else:
            kind = "other"
        lines.append({
            "label": ln.get("display_label") or ln.get("label") or ln.get("provider_name"),
            "provider": ln.get("provider_id"),
            "kind": kind,
            "url": u if kind != "resolve" else "",
            "ticket": u if kind == "resolve" else "",
            "sid": ln.get("playback_source_id") or ln.get("id"),
            "resolved": bool(ln.get("resolved")),
            "selected": bool(ln.get("selected")),
            "level": ln.get("minimum_user_level"),
        })
    order = {"hls": 0, "mp4": 1, "resolve": 2, "page": 3, "other": 4}
    def _is4k(s):
        s = (s or "").upper()
        return ("4K" in s) or ("2160" in s) or ("极高" in (s or "")) or ("蓝光" in (s or ""))
    for _l in lines:
        _l["is4k"] = _is4k(_l.get("label")) or _is4k(_l.get("provider"))
    # KANJU_4K_PATCH: 4K 优先（同 kind 内 4K 排最前）
    lines.sort(key=lambda x: (0 if x.get("is4k") else 1, order.get(x["kind"], 9), x["label"] or ""))
    cur = d.get("current_episode") or {}
    def _ep(e):
        return {"title": e.get("display_name") or e.get("title"),
                "number": e.get("episode_number") or e.get("number") or e.get("sequence_index"),
                "key": e.get("episode_key"),
                "prev": e.get("previous_episode_token"),
                "next": e.get("next_episode_token"),
                "token": e.get("token")}
    return jsonify({"ok": True, "token": token,
                    "current": _ep(cur),
                    "lines": lines,
                    "pagination": d.get("episode_pagination"),
                    "episodes": [_ep(e) for e in (d.get("episodes") or [])]})


# ---------------- 车机会话与微信激励广告解锁系统 ----------------
CAR_SESSIONS = {}
CAR_USERS = {}
WX_APPID = os.environ.get("WX_APPID", "wxeba479c6ddef7438")
WX_SECRET = os.environ.get("WX_SECRET", "")
WX_AD_UNIT_ID = os.environ.get("WX_AD_UNIT_ID", "adunit-f64d595adc890de6")
JWT_SECRET = os.environ.get("JWT_SECRET", "")
CAR_DOMAIN = os.environ.get("CAR_DOMAIN", "car.198386.xyz")

def generate_car_token(openid):
    payload = f"{openid}:{int(time.time() * 1000)}"
    sig = hmac.new(JWT_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    import base64
    return f"{base64.b64encode(payload.encode()).decode()}.{sig}"

def verify_car_token(tok):
    if not tok or "." not in tok:
        return None
    try:
        import base64
        b64_p, sig = tok.split(".", 1)
        payload = base64.b64decode(b64_p).decode()
        openid = payload.split(":", 1)[0]
        expected = hmac.new(JWT_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
        if sig == expected:
            return openid
    except Exception:
        pass
    return None

@app.route("/api/qrcode")
def api_qrcode():
    text = request.args.get("text") or request.args.get("url") or f"https://{CAR_DOMAIN}/scan/"
    try:
        import qrcode, qrcode.image.svg, io
        factory = qrcode.image.svg.SvgPathImage
        img = qrcode.make(text, image_factory=factory)
        buf = io.BytesIO()
        img.save(buf)
        svg_bytes = buf.getvalue()
        return Response(svg_bytes, mimetype="image/svg+xml", headers={"Cache-Control": "public, max-age=60"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/auth/session/create", methods=["POST"])
def api_car_session_create():
    action = request.args.get("action") or "login"
    sid = f"sid_{int(time.time()*1000)}_{secrets.token_hex(4)}"
    qr_url = f"https://{CAR_DOMAIN}/scan/?sid={sid}&action={action}"
    CAR_SESSIONS[sid] = {
        "sid": sid,
        "action": action,
        "status": "pending",
        "created_at": time.time()
    }
    return jsonify({"ok": True, "sid": sid, "qr_url": qr_url})

@app.route("/api/auth/session/status")
def api_car_session_status():
    sid = request.args.get("sid")
    if not sid or sid not in CAR_SESSIONS:
        return jsonify({"ok": True, "status": "pending"})
    return jsonify({"ok": True, **CAR_SESSIONS[sid]})

@app.route("/api/auth/wechat/login", methods=["POST"])
def api_car_wechat_login():
    data = request.get_json(silent=True) or {}
    code = data.get("code")
    sid = data.get("sid") or ""
    if not code:
        return jsonify({"ok": False, "error": "缺少 code 凭证"}), 400
    try:
        wx_url = f"https://api.weixin.qq.com/sns/jscode2session?appid={WX_APPID}&secret={WX_SECRET}&js_code={code}&grant_type=authorization_code"
        r = requests.get(wx_url, timeout=8)
        wxd = r.json()
        openid = wxd.get("openid")
        if not openid:
            return jsonify({"ok": False, "error": wxd.get("errmsg") or "微信登录失败", "errcode": wxd.get("errcode")}), 400
        
        profile = CAR_USERS.get(openid)
        is_new = False
        now_ts = int(time.time() * 1000)
        if not profile:
            is_new = True
            profile = {
                "openid": openid,
                "created_at": now_ts,
                "quota_expire_at": now_ts + 7200 * 1000,
                "ads_watched_total": 0
            }
            CAR_USERS[openid] = profile
        
        token = generate_car_token(openid)
        if sid and sid in CAR_SESSIONS:
            CAR_SESSIONS[sid].update({
                "status": "bound",
                "openid": openid,
                "token": token,
                "quota_expire_at": profile["quota_expire_at"],
                "updated_at": now_ts
            })
        return jsonify({
            "ok": True,
            "openid": openid,
            "token": token,
            "quota_expire_at": profile["quota_expire_at"],
            "is_new": is_new
        })
    except Exception as e:
        return jsonify({"ok": False, "error": f"微信服务连接异常: {e}"}), 502

@app.route("/api/ad/complete", methods=["POST"])
def api_car_ad_complete():
    data = request.get_json(silent=True) or {}
    openid = data.get("openid")
    sid = data.get("sid") or ""
    ad_unit = data.get("ad_unit_id") or WX_AD_UNIT_ID
    if not openid:
        return jsonify({"ok": False, "error": "缺少 openid"}), 400
    
    now_ts = int(time.time() * 1000)
    profile = CAR_USERS.get(openid) or {
        "openid": openid,
        "created_at": now_ts,
        "quota_expire_at": 0,
        "ads_watched_total": 0
    }
    cur_exp = max(now_ts, profile.get("quota_expire_at") or 0)
    profile["quota_expire_at"] = cur_exp + 7200 * 1000
    profile["ads_watched_total"] = (profile.get("ads_watched_total") or 0) + 1
    CAR_USERS[openid] = profile

    if sid and sid in CAR_SESSIONS:
        CAR_SESSIONS[sid].update({
            "status": "unlocked",
            "openid": openid,
            "quota_expire_at": profile["quota_expire_at"],
            "ad_completed_at": now_ts
        })
    return jsonify({
        "ok": True,
        "quota_expire_at": profile["quota_expire_at"],
        "unlocked_minutes": 120,
        "ads_watched_total": profile["ads_watched_total"]
    })

@app.route("/api/user/status")
def api_car_user_status():
    auth_h = request.headers.get("Authorization") or ""
    token = auth_h.replace("Bearer ", "").strip() or request.args.get("token") or ""
    openid = verify_car_token(token) or request.args.get("openid")
    if not openid:
        return jsonify({"ok": False, "error": "未登录", "is_valid": False}), 401
    profile = CAR_USERS.get(openid) or {}
    q_exp = profile.get("quota_expire_at") or 0
    now_ts = int(time.time() * 1000)
    rem_sec = max(0, int((q_exp - now_ts) / 1000))
    return jsonify({
        "ok": True,
        "openid": openid,
        "quota_expire_at": q_exp,
        "remaining_seconds": rem_sec,
        "is_valid": rem_sec > 0
    })

@app.route("/scan/")
def scan_page():
    return """<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>剧场8 · 车机联动绑定</title>
  <style>
    body { background: #0b0e14; color: #fff; font-family: system-ui, sans-serif; display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100vh; margin: 0; text-align: center; padding: 20px; box-sizing: border-box; }
    .card { background: #161b22; border: 1px solid #30363d; border-radius: 20px; padding: 32px 24px; max-width: 360px; width: 100%; }
    .icon { font-size: 54px; margin-bottom: 12px; }
    h2 { margin: 8px 0; font-size: 22px; color: #00e5ff; }
    p { color: #8b949e; font-size: 14px; line-height: 1.6; }
  </style>
</head>
<body>
  <div class="card">
    <div class="icon">🚗</div>
    <h2>剧场8 · 车载影院助手</h2>
    <p>请使用<b>手机微信【扫一扫】</b>扫描车机大屏二维码打开小程序，自动完成绑定与看广告解锁！</p>
    <div style="margin-top: 18px; padding: 12px 14px; border-radius: 14px; background: rgba(245, 158, 11, 0.08); border: 1px solid rgba(245, 158, 11, 0.35); text-align: left; font-size: 11px; color: #94a3b8; line-height: 1.6;">
      <strong style="color: #f59e0b; display: block; margin-bottom: 4px; font-size: 12px;">⚠️ 安全驾驶与行车免责声明：</strong>
      1. 本服务仅供机动车在<b>驻车（P档停稳）</b>状态下或由<b>副驾驶/后排乘员</b>娱乐使用；<br>
      2. 严禁驾驶员在驾车行驶途中（包括开启辅助驾驶时）分心观看视频；<br>
      3. 驾驶员对行车安全负全部责任。因违规分心看视频导致的一切违章、事故或损失，均由驾驶人自行承担，与本平台无关。
    </div>
  </div>
</body>
</html>"""


@app.route("/api/live/channels")
def api_live_channels():
    """全国高清电视直播列表接口 (64 路央视与省卫视)"""
    try:
        import urllib.request
        req = urllib.request.Request("https://car.198386.xyz/api/live/channels", headers={"User-Agent": "kanju-local"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return Response(resp.read(), mimetype="application/json", headers={"Access-Control-Allow-Origin": "*"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/live/<slug>.m3u8")
def api_live_m3u8(slug):
    """全国高清电视直播 HLS 实时流动态获取"""
    try:
        import urllib.request
        req = urllib.request.Request(f"https://car.198386.xyz/live/{slug}.m3u8", headers={"User-Agent": "kanju-local"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return Response(resp.read(), mimetype="application/vnd.apple.mpegurl", headers={"Access-Control-Allow-Origin": "*"})
    except Exception as e:
        return Response(f"error: {e}", status=503)


@app.route("/all.m3u")
def api_all_m3u():
    """IPTV 订阅源列表"""
    try:
        import urllib.request
        req = urllib.request.Request("https://car.198386.xyz/all.m3u", headers={"User-Agent": "kanju-local"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return Response(resp.read(), mimetype="application/vnd.apple.mpegurl", headers={"Access-Control-Allow-Origin": "*"})
    except Exception as e:
        return Response(f"error: {e}", status=503)


@app.route("/api/car/play/<path:token>")
def api_car_play(token):
    """车机专属极速播放线路接口：
    1. 彻底移除网盘 4K 源（不加载 115、夸克、UC，防止超大原画文件导致车机卡顿、缓冲和流量耗尽）；
    2. 第一梯队：看剧官方 4K 直链 (Kanju 4K)；
    3. 第二梯队：本地 4K 蓝光采集专线 (暴风4K, 非凡4K, 量子4K, 天空4K)；
    4. 第三梯队：1080P 高清与普通采集源；
    5. 自动解析 resolve:// 票据为即开型 m3u8 HLS 直链，专为车机 WebGL Canvas 秒开优化。
    """
    m_title = (request.args.get("title") or "").strip()
    try:
        ep_num = int(request.args.get("ep") or "1")
    except Exception:
        ep_num = 1

    # 尝试从全局映射与缓存中读取片名
    if not m_title:
        ep_info = _EP_TOKEN_MAP.get(token) or {}
        m_title = ep_info.get("title") or ""
        ep_num = ep_info.get("ep_num") or ep_num

    if not m_title:
        tok_cache = get_catalog_cache(f"tok:{token}")
        if tok_cache:
            m_title = tok_cache.get("title") or ""
            ep_num = tok_cache.get("ep_num") or ep_num

    # 免广告特权门禁核验
    auth_h = request.headers.get("Authorization") or ""
    u_token = auth_h.replace("Bearer ", "").strip() or request.args.get("user_token") or ""
    u_openid = verify_car_token(u_token) or request.args.get("openid")

    if u_openid:
        u_prof = CAR_USERS.get(u_openid) or {}
        has_quota = (u_prof.get("quota_expire_at") or 0) > int(time.time() * 1000)
        if not has_quota and request.args.get("bypass_ad") != "1":
            return jsonify({
                "ok": False,
                "need_ad": True,
                "error": "观影时长已耗尽，请使用微信扫码观看广告免费解锁",
                "ad_unit_id": WX_AD_UNIT_ID
            }), 403

    # 1. 获取看剧上游原始线路并过滤掉所有网盘
    _sx = _session_extra()
    d, err = api_get("/v1/playback/episodes/" + token + "?offset=0&limit=48",
                     cache_key="car_pb_" + hashlib.md5((token + ("_s" if _sx else "")).encode()).hexdigest(),
                     ttl=1800, extra=_sx)
    
    raw_lines = (d.get("line_options") or []) if (not err and isinstance(d, dict)) else []

    juchang8_4k_lines = []
    juchang8_normal_lines = []

    def _is4k(s):
        s = (s or "").upper()
        return ("4K" in s) or ("2160" in s) or ("极高" in (s or "")) or ("蓝光" in (s or ""))

    def _is_junk_url(url_str):
        if not url_str or not isinstance(url_str, str):
            return True
        us = url_str.lower().split("?")[0]
        if any(us.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".html", ".htm", ".bmp")):
            return True
        if any(k in url_str.lower() for k in ("byteimg.com", "image.image", "tplv-", "youku.com/v_show", "iqiyi.com/v_", "v.qq.com/x/cover", "bilibili.com/video")):
            return True
        return False

    for ln in raw_lines:
        u = ln.get("url") or ""
        lbl = ln.get("display_label") or ln.get("label") or ln.get("provider_name") or ""
        # 严格过滤任何网盘源 (115, 夸克, UC)
        if any(k in lbl for k in ("网盘", "115", "夸克", "UC")):
            continue
        if any(k in u for k in ("/api/pan/", "pan.quark.cn", "115.com", "drive.uc.cn")):
            continue

        kind = "hls" if ".m3u8" in u else ("mp4" if ".mp4" in u else ("resolve" if u.startswith("resolve://") else "other"))
        is4k = _is4k(lbl) or _is4k(ln.get("provider_id")) or bool(ln.get("is_4k"))

        # 如果是 resolve:// 票据，换成直链
        real_url = u
        if kind == "resolve":
            ticket = u[10:] if u.startswith("resolve://") else u
            now = int(time.time())
            cache_key = f"ticket:{ticket}"
            cached = KC._RESOLVE_CACHE.get(cache_key)
            if cached and cached.get("expire_at", 0) > now:
                real_url = (cached.get("data", {}).get("line") or {}).get("url") or ""
            else:
                try:
                    st_up, r_up = up_req("POST", "/v1/playback/resolve-line?view=compact", {"ticket": ticket}, timeout=6)
                    if st_up in (200, 201) and isinstance(r_up, dict):
                        KC._RESOLVE_CACHE[cache_key] = {"data": r_up, "expire_at": now + 7200}
                        real_url = (r_up.get("line") or {}).get("url") or ""
                except Exception:
                    pass

        if not real_url or _is_junk_url(real_url):
            continue

        item = {
            "label": f"★ 4K超清(需大带宽) · {lbl}" if is4k else f"⚡ 1080P极速秒开 · {lbl}",
            "kind": "hls" if ".m3u8" in real_url else kind,
            "url": real_url,
            "is_4k": is4k,
            "source_type": "juchang8"
        }
        if is4k:
            juchang8_4k_lines.append(item)
        else:
            juchang8_normal_lines.append(item)

    # 2. 获取本地 4K 采集源（暴风4K, 非凡4K, 量子4K, 天空4K）与普通采集源
    collector_4k_lines = []
    collector_normal_lines = []

    if m_title:
        try:
            c_lines = KC.build_local_line_options(m_title, episode_index=ep_num)
            for cl in c_lines:
                u = cl.get("url") or ""
                if not u or _is_junk_url(u):
                    continue
                # 自动规整网页跳转层，直接获取真实 m3u8 直链
                if ("/play/" in u or "/share/" in u) and not (".m3u8" in u or ".mp4" in u):
                    u = u.rstrip("/") + "/index.m3u8"
                lbl = cl.get("label") or "采集线路"
                is4k = bool(cl.get("is_4k")) or _is4k(lbl)
                is_fast = any(k in lbl for k in ("极速", "非凡", "量子", "暴风", "天空", "秒开", "快播"))
                c_item = {
                    "label": f"★ 4K超清(需大带宽) · {lbl}" if is4k else (f"⚡ 1080P极速秒开 · {lbl}" if is_fast else f"1080P备用 · {lbl}"),
                    "kind": "hls" if ".m3u8" in u else "mp4",
                    "url": u,
                    "is_4k": is4k,
                    "source_type": "collector"
                }
                if is4k:
                    collector_4k_lines.append(c_item)
                else:
                    collector_normal_lines.append(c_item)
        except Exception as e:
            print(f"[CarPlay] Collector lines error: {e}")

    # 3. 车机专属极速优先排序（优先 HLS .m3u8 分片流秒开，杜绝大 MP4 缓冲卡顿与防盗链）：
    # 梯队 1: 极速秒开 HLS 专线（分片即开，0 缓冲，WebCodecs 硬件直解首选）
    # 梯队 2: 普通/MP4 备用流
    # 梯队 3: 4K 超清专线（排在列表末尾，大带宽 Wi-Fi 备用）
    hls_fast = []
    other_fast = []
    bitrate_4k_lines = [l for l in (juchang8_4k_lines + collector_4k_lines) if l.get("url")]

    for l in (collector_normal_lines + juchang8_normal_lines):
        if not l.get("url"):
            continue
        u = l.get("url")
        if ".m3u8" in u:
            hls_fast.append(l)
        else:
            other_fast.append(l)

    raw_final = hls_fast + other_fast + bitrate_4k_lines
    seen_urls = set()
    final_lines = []
    for item in raw_final:
        u = item.get("url")
        if u and u not in seen_urls:
            seen_urls.add(u)
            final_lines.append(item)

    return jsonify({
        "ok": True,
        "token": token,
        "title": m_title,
        "ep_num": ep_num,
        "lines": final_lines,
        "total_4k": len(juchang8_4k_lines) + len(collector_4k_lines),
        "total_normal": len(juchang8_normal_lines) + len(collector_normal_lines)
    })


_PAN_TICKET_CACHE = {}


def _pan_ref_for(pan_type, target_url=""):
    pt = (pan_type or "").lower()
    tu = (target_url or "").lower()
    if "115" in pt or "115.com" in tu or "115cdn" in tu or "cpats" in tu:
        return "https://115.com/"
    if pt == "uc" or "uc.cn" in tu or "ucweb.com" in tu:
        return "https://drive.uc.cn/"
    return "https://pan.quark.cn/"


def _encode_pan_ticket(payload):
    import base64
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "resolve://pan:" + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_pan_ticket(ticket):
    import base64
    t = (ticket or "").strip()
    if t.startswith("resolve://"):
        t = t[10:]
    if not t.startswith("pan:"):
        return None
    b64 = t[4:]
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(b64 + pad).decode("utf-8"))
    except Exception:
        return None


def _resolve_pan_ticket_line(ticket):
    """实时解析夸克/UC/115 网盘票据，返回准确的代理地址与真实 url_kind ('m3u8' 或 'mp4')"""
    meta = _decode_pan_ticket(ticket)
    if not isinstance(meta, dict):
        return 400, {"ok": False, "error": {"code": "invalid_pan_ticket", "message": "无效的网盘解析票据"}}
    pwd_id = (meta.get("pwd_id") or "").strip()
    pan_type = (meta.get("pan_type") or "quark").lower()
    passcode = (meta.get("passcode") or "").strip()
    title = (meta.get("title") or "").strip()
    m_year = meta.get("year")
    ep_num = meta.get("ep")
    strict_ep = bool(meta.get("strict"))

    if not KM.user_can_4k(_me()):
        return 403, {"ok": False, "error": {"code": "4k_forbidden", "message": "当前账号仅支持 1080P 极速播放，如需 4K 权限请联系管理员开启"}}

    if pan_type == "uc":
        return 502, {"ok": False, "error": {"code": "pan_disabled", "message": "UC网盘播放已停用，仅保留115与夸克4K"}}

    # 构建待尝试的候选列表（pwd_id == "auto" 时复用正在进行的后台搜索，并自动依次尝试前 3 个已绑定网盘分享，仅保留 115 与夸克）
    candidates = []
    if pwd_id == "auto" and title:
        try:
            shares = [
                s for s in (_pan_search_budget(title, 8.0) or KPAN.search_pan_shares(title) or [])
                if (s.get("pan_type") or "").lower() != "uc"
            ]
            playable = {pt for pt in ("115", "quark") if KPAN.has_playable_pan_account(pt)}
            shares.sort(key=lambda x: (0 if (x.get("pan_type") or "").lower() in playable else 1))
            for s in shares[:3]:
                pt = (s.get("pan_type") or pan_type or "quark").lower()
                pw = s.get("pwd_id") or s.get("share_url") or ""
                if pw and (not playable or pt in playable):
                    candidates.append((pt, pw, s.get("passcode") or ""))
            if not candidates and shares:
                s0 = shares[0]
                candidates.append(((s0.get("pan_type") or pan_type or "quark").lower(),
                                   s0.get("pwd_id") or s0.get("share_url") or "",
                                   s0.get("passcode") or ""))
        except Exception as e:
            print(f"[KanjuPan] auto ticket search error: {e}")
    elif pwd_id and pwd_id != "auto":
        candidates.append((pan_type, pwd_id, passcode))

    if not candidates:
        return 502, {"ok": False, "error": {"code": "pan_not_found", "message": "暂未找到可用网盘分享"}}

    now = int(time.time())
    res = {"ok": False, "error": "网盘取流失败"}
    chosen_pt, chosen_pwd = pan_type, pwd_id

    for cand_pt, cand_pwd, cand_pc in candidates:
        chosen_pt, chosen_pwd = cand_pt, cand_pwd
        if not cand_pc:
            try:
                with KPAN._db() as conn:
                    row = conn.execute(
                        "SELECT passcode FROM pan_shares_index WHERE pwd_id=? ORDER BY id DESC LIMIT 1",
                        (cand_pwd,),
                    ).fetchone()
                    if row and row["passcode"]:
                        cand_pc = row["passcode"]
            except Exception:
                pass

        ck = (cand_pt, cand_pwd, ep_num if strict_ep else None, m_year, title)
        hit = _PAN_TICKET_CACHE.get(ck)
        if hit and hit["expire_at"] > now:
            res = hit["res"]
        else:
            try:
                KPAN.set_preferred_episode(ep_num, strict=strict_ep, year=m_year, title=title)
                res = KPAN.parse_pan_video_link(cand_pwd, cand_pt, passcode=cand_pc)
            except Exception as e:
                res = {"ok": False, "error": str(e)}
            finally:
                try:
                    KPAN.set_preferred_episode(None, strict=False, year=None, title=None)
                except Exception:
                    pass
            if res.get("ok") and res.get("stream_url"):
                if len(_PAN_TICKET_CACHE) > 200:
                    _PAN_TICKET_CACHE.clear()
                _PAN_TICKET_CACHE[ck] = {"res": res, "expire_at": now + 300}
        if res.get("ok") and (res.get("stream_url") or ((res.get("files") or [{}])[0].get("stream_url"))):
            break

    pan_type, pwd_id = chosen_pt, chosen_pwd

    if not res.get("ok"):
        err = res.get("error") or "网盘取流失败"
        print(f"[KanjuPan] resolve-line 失败 ({pan_type}:{pwd_id}): {err}")
        return 502, {"ok": False, "error": {"code": "pan_resolve_failed", "message": err}}

    target_url = res.get("stream_url") or ((res.get("files") or [{}])[0].get("stream_url")) or ""
    if not target_url.startswith("http"):
        return 502, {"ok": False, "error": {"code": "pan_no_url", "message": "网盘未返回有效播放地址"}}

    actual_kind = "m3u8" if (res.get("url_kind") == "m3u8" or ".m3u8" in target_url.lower()) else "mp4"
    ref = _pan_ref_for(pan_type, target_url)
    proxy_url = f"/proxy?u={urllib.parse.quote(target_url, safe='')}&ref={urllib.parse.quote(ref, safe='')}"
    if actual_kind == "m3u8":
        proxy_url += "&format=m3u8"

    line_id = meta.get("id") or f"local:pan:{pan_type}:1"
    label = meta.get("label") or f"{pan_type.upper()}网盘 · {res.get('quality') or '4K原画'}"
    play_from = meta.get("play_from") or f"pan_{pan_type}"
    # 记住本次实际解析成功的网盘片源，供播放历史续播时精准恢复同一片源
    try:
        u_cur = _me()
        KM.hist_save_line(
            u_cur["id"] if u_cur else 0,
            cid=meta.get("cid") or "",
            title=title,
            line_id=line_id,
            line_label=label,
            play_from=play_from,
            pan_pwd_id=pwd_id,
        )
    except Exception:
        pass
    ep_count = 1
    try:
        ep_count = max(0, int(meta.get("episode_count") or 1))
    except Exception:
        ep_count = 1
    return 200, {
        "object": "playback.line.resolve",
        "token": str(meta.get("token") or ""),
        "episode_count": ep_count,
        "view": "compact",
        "line": {
            "id": line_id,
            "playback_source_id": line_id,
            "provider_id": "local_pan",
            "provider_name": label,
            "play_from": play_from,
            "label": label,
            "display_label": label,
            "url": proxy_url,
            "url_kind": actual_kind,
            "resolved": True,
            "resolve_mode": "direct",
            "resolve_required": False,
            "default_priority": False,
            "minimum_user_level": 0,
            "price_multiplier_bps": 0,
        },
    }


@app.route("/api/resolve_line")
def api_resolve_line():
    """解析线路：带运营者上游会话通过 POST /v1/playback/resolve-line 立即把 resolve:// 票据换成直链（解决 4K 解析慢与失败问题）。"""
    token = request.args.get("token") or ""
    sid = request.args.get("sid") or ""
    ticket = (request.args.get("ticket") or "").strip()

    if ticket:
        if ticket.startswith("resolve://"):
            ticket = ticket[10:]
    elif token and sid:
        sx = _session_extra()
        d, err = api_get("/v1/playback/episodes/" + token + "?offset=0&limit=48", ttl=1800, extra=sx)
        if d:
            for ln in (d.get("line_options") or []):
                if (ln.get("playback_source_id") or ln.get("id")) == sid:
                    u = ln.get("url") or ln.get("resolve_ticket") or ""
                    if u.startswith("resolve://"):
                        ticket = u[10:]
                    else:
                        ticket = u
                    break

    if not ticket:
        return jsonify({"ok": False, "error": "未能获取该线路的解析票据 (ticket)"}), 400

    if ticket.startswith("pan:"):
        st_p, r_p = _resolve_pan_ticket_line(ticket)
        if st_p == 200:
            line = r_p.get("line") or {}
            uk = line.get("url_kind") or "mp4"
            return jsonify({
                "ok": True,
                "url": line.get("url") or "",
                "kind": "hls" if uk == "m3u8" else uk,
                "label": line.get("display_label") or line.get("label") or "4K",
                "tries": 1,
            })
        err_msg = (r_p.get("error") or {}).get("message") if isinstance(r_p, dict) else "网盘解析失败"
        return jsonify({"ok": False, "error": err_msg}), st_p

    # 优先查本地 2 小时缓存
    cache_key = f"ticket_res:{ticket[:48]}"
    now = int(time.time())
    if cache_key in KC._RESOLVE_CACHE and KC._RESOLVE_CACHE[cache_key]["expire_at"] > now:
        cached_line = KC._RESOLVE_CACHE[cache_key]["data"].get("line") or {}
        resolved_url = cached_line.get("url") or ""
        if resolved_url:
            kind = "hls" if ".m3u8" in resolved_url else ("mp4" if ".mp4" in resolved_url else "page")
            return jsonify({
                "ok": True,
                "url": resolved_url,
                "kind": kind,
                "label": cached_line.get("display_label") or cached_line.get("label") or "4K",
                "tries": 1
            })

    path = "/v1/playback/resolve-line?view=compact"
    st, r = up_req("POST", path, {"ticket": ticket}, timeout=20)
    if st in (200, 201) and isinstance(r, dict):
        KC._RESOLVE_CACHE[cache_key] = {"data": r, "expire_at": now + 7200}
        line = r.get("line") or {}
        resolved_url = line.get("url") or ""
        if resolved_url:
            kind = "hls" if ".m3u8" in resolved_url else ("mp4" if ".mp4" in resolved_url else "page")
            return jsonify({
                "ok": True,
                "url": resolved_url,
                "kind": kind,
                "label": line.get("display_label") or line.get("label") or "4K",
                "tries": 1
            })

    err_msg = r.get("error", {}).get("message") if isinstance(r, dict) and isinstance(r.get("error"), dict) else (r.get("error") if isinstance(r, dict) else f"上游状态码 {st}")
    return jsonify({"ok": False, "error": f"解析失败: {err_msg}"}), 502


def _pan_proxy_headers(u, ref, range_hdr=None):
    """根据目标 URL / Referer 构建网盘防盗链请求头（自动注入 115 / 夸克 / UC 最新 Cookie 与客户端 UA）"""
    import urllib.parse as up
    pu = up.urlparse(u)
    netloc = (pu.netloc or "").lower()
    ref_l = (ref or "").lower()
    h = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": ref,
        "Origin": ref.rstrip("/"),
    }
    if range_hdr:
        h["Range"] = range_hdr

    qu_pan = None
    if "115.com" in netloc or "115cdn" in netloc or "cpats" in netloc or ref_l == "https://115.com/":
        ck_115 = KPAN.get_active_pan_cookie("115")
        if ck_115:
            h["Cookie"] = ck_115
    elif ("quark" in netloc or "uc.cn" in netloc or "ucweb.com" in netloc
          or ref_l in ("https://pan.quark.cn/", "https://drive.uc.cn/")):
        try:
            import juchang8_qu as QU
            qu_ua, qu_ref, qu_pan = QU.ua_for_host(netloc, ref)
            qu_pan = qu_pan or ("uc" if "drive.uc.cn" in ref_l else "quark")
            d = QU.DRIVES.get(qu_pan) or {}
            ck_qu = QU.get_live_cookie(qu_pan) or KPAN.get_active_pan_cookie(qu_pan)
            if ck_qu:
                h["Cookie"] = ck_qu
            if qu_ua or d.get("ua"):
                h["User-Agent"] = qu_ua or d["ua"]
            if qu_ref or d.get("ref"):
                r_use = qu_ref or d["ref"]
                h["Referer"] = r_use
                h["Origin"] = r_use.rstrip("/")
        except Exception:
            qu_pan = "uc" if "drive.uc.cn" in ref_l else "quark"
            ck_qu = KPAN.get_active_pan_cookie(qu_pan)
            if ck_qu:
                h["Cookie"] = ck_qu
    return h, qu_pan


def _sync_pan_resp_cookie(qu_pan, resp):
    """把夸克/UC CDN 或接口响应里刷新下发的 __puus / Video-Auth 写回实时 Cookie 缓存"""
    if qu_pan in ("quark", "uc") and resp is not None:
        try:
            import juchang8_qu as QU
            QU.update_live_cookie(qu_pan, resp)
        except Exception:
            pass


def _proxy_prefix():
    if not request:
        return ""
    host_url = request.host_url.rstrip("/")
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if proto == "https" and host_url.startswith("http://"):
        host_url = "https://" + host_url[7:]
    return host_url


def _strip_m3u8_ads(txt, base_url=""):
    """智能检测并剔除 HLS m3u8 中的贴片广告（片头/中插/片尾赌博等 DISCONTINUITY 拼接广告切片）"""
    if "#EXT-X-DISCONTINUITY" not in txt or "#EXTINF:" not in txt:
        return txt
    try:
        lines = [l.strip() for l in txt.splitlines() if l.strip()]
        header = []
        blocks = []
        cur = []
        footer = []
        in_body = False
        for l in lines:
            if l == "#EXT-X-ENDLIST":
                footer.append(l)
                continue
            if not in_body:
                if l.startswith("#EXTINF:") or l.startswith("#EXT-X-KEY:") or l.startswith("#EXT-X-DISCONTINUITY") or (not l.startswith("#")):
                    in_body = True
                else:
                    header.append(l)
                    continue
            if l == "#EXT-X-DISCONTINUITY":
                if cur:
                    blocks.append(cur)
                    cur = []
            else:
                cur.append(l)
        if cur:
            blocks.append(cur)
        if len(blocks) < 2:
            return txt

        def _dir_prefix(seg_u):
            full = urllib.parse.urljoin(base_url, seg_u) if base_url else seg_u
            p = urllib.parse.urlparse(full)
            path = p.path or ""
            d = path.rsplit("/", 1)[0] if "/" in path else ""
            return f"{p.netloc}{d}"

        stats = []
        prefix_dur = {}
        total_dur_all = 0.0
        for blk in blocks:
            dur = 0.0
            segs = 0
            prefixes = {}
            has_aes = False
            has_none_key = False
            for l in blk:
                if l.startswith("#EXTINF:"):
                    try:
                        dur += float(l.split(":", 1)[1].split(",", 1)[0])
                    except Exception:
                        pass
                elif l.startswith("#EXT-X-KEY:"):
                    if "METHOD=NONE" in l.upper():
                        has_none_key = True
                    elif "AES-128" in l.upper():
                        has_aes = True
                elif not l.startswith("#"):
                    segs += 1
                    px = _dir_prefix(l)
                    prefixes[px] = prefixes.get(px, 0) + 1
            dom_px = max(prefixes.items(), key=lambda x: x[1])[0] if prefixes else ""
            stats.append({"blk": blk, "dur": dur, "segs": segs, "px": dom_px, "aes": has_aes, "none_key": has_none_key})
            if dom_px:
                prefix_dur[dom_px] = prefix_dur.get(dom_px, 0.0) + dur
            total_dur_all += dur

        if not prefix_dur or total_dur_all < 60:
            return txt

        main_px = max(prefix_dur.items(), key=lambda x: x[1])[0]
        main_has_aes = any(s["aes"] for s in stats if s["px"] == main_px)
        kept = []
        removed_dur = 0.0
        removed_cnt = 0
        for s in stats:
            is_ad = False
            if s["segs"] == 0:
                is_ad = True
            elif s["px"] and s["px"] != main_px and s["dur"] <= 95.0:
                # 典型拼接贴片广告：不同目录前缀且时长 <= 95 秒（如片头/中插赌博广告）
                is_ad = True
            elif main_has_aes and s["none_key"] and not s["aes"] and s["dur"] <= 60.0 and total_dur_all > 300.0:
                # 正片全程 AES-128 加密，插播未加密短片段
                is_ad = True
            if is_ad:
                removed_dur += s["dur"]
                removed_cnt += 1
            else:
                kept.append(s["blk"])

        if removed_cnt == 0 or not kept:
            return txt

        out_lines = list(header)
        for idx, blk in enumerate(kept):
            if idx > 0:
                out_lines.append("#EXT-X-DISCONTINUITY")
            out_lines.extend(blk)
        out_lines.extend(footer)
        print(f"[AdStrip] 自动剔除 {removed_cnt} 段贴片广告（共跳过 {removed_dur:.1f}s）", flush=True)
        return "\n".join(out_lines)
    except Exception:
        return txt


def proxy_m3u8_directly(u, ref):
    """就地重写并直出 m3u8 播放列表；若上游实际返回的是 MP4 等二进制流，则自动无缝流式透传，绝不整文件读入内存"""
    import urllib.parse as up
    pu_m = up.urlparse(u)
    explicit_m3u8 = (".m3u8" in (pu_m.path or "").lower()) or ("m3u8" in (request.args.get("format", "") if request else "").lower())
    # 关键修复：对明确是 m3u8 清单的请求绝不向上游透传 Range: bytes=0-1，避免上游返回 2 字节 206 text/plain 导致 iOS 原生播放器拒播！
    range_hdr = None if explicit_m3u8 else (request.headers.get("Range") if request else None)
    h, qu_pan = _pan_proxy_headers(u, ref, range_hdr=range_hdr)

    def wrap(absu, r_ref):
        return _proxy_prefix() + "/proxy?u=" + up.quote(absu, safe="") + "&ref=" + up.quote(r_ref, safe="")

    try:
        r = _sess.get(u, headers=h, timeout=25, allow_redirects=True, stream=True)
    except Exception as e:
        return "upstream error %s" % e, 502

    _sync_pan_resp_cookie(qu_pan, r)

    if r.status_code not in (200, 206):
        st_code = r.status_code
        if qu_pan and st_code in (403, 412):
            print(f"[KanjuPan] {qu_pan} CDN 返回 HTTP {st_code} (m3u8代理): {u[:90]}")
        r.close()
        return "upstream %s" % st_code, st_code

    ct = (r.headers.get("Content-Type") or "").lower()
    it = r.iter_content(65536)
    first_chunk = b""
    try:
        for ch in it:
            if ch:
                first_chunk = ch
                break
    except Exception as e:
        r.close()
        return "upstream read error %s" % e, 502

    looks_m3u8 = ("mpegurl" in ct) or (b"#EXTM3U" in first_chunk[:512])
    if not looks_m3u8:
        # 上游实际是 MP4 / 二进制流，严禁整文件读入内存，直接流式透传！
        hdr = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "*",
            "Cache-Control": "no-store",
        }
        for fwd in ("Content-Range", "Accept-Ranges", "Content-Length", "Content-Type"):
            if fwd in r.headers:
                hdr[fwd] = r.headers[fwd]

        def passthrough():
            try:
                if first_chunk:
                    yield first_chunk
                for chunk in it:
                    if chunk:
                        yield chunk
            finally:
                r.close()

        return Response(passthrough(), status=r.status_code, headers=hdr)

    # 真正的 m3u8 文本清单（通常几十 KB ~ 几百 KB，设 8MB 上限防异常内存占用）
    buf = bytearray(first_chunk)
    try:
        for chunk in it:
            if chunk:
                buf.extend(chunk)
                if len(buf) > 8 * 1024 * 1024:
                    break
    finally:
        r.close()

    txt = bytes(buf).decode("utf-8", "ignore")
    base_url = r.url
    txt = _strip_m3u8_ads(txt, base_url)
    # 若上游 CDN 本身已支持全站跨域 (ACAO: *) 且为 HTTPS 非网盘鉴权源：
    # 仅保留子 m3u8（确保二级清单同样去广告）与 16B 的 AES Key 走 /proxy，
    # 所有重流量 .ts 媒体分片全部直连上游 CDN，彻底消除服务器双向转发瓶颈导致的卡顿！
    acao = (r.headers.get("Access-Control-Allow-Origin") or "").strip()
    direct_ts_ok = (acao == "*") and (not qu_pan) and base_url.startswith("https://")
    out = []
    for line in txt.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            def _rw(m):
                v = m.group(2)
                if v.startswith("data:"):
                    return m.group(0)
                return '%s"%s"' % (m.group(1), wrap(up.urljoin(base_url, v), ref))
            out.append(re.sub(r'(URI=)"([^"]+)"', _rw, s))
        else:
            abs_u = up.urljoin(base_url, s)
            is_sub_m3u8 = ".m3u8" in up.urlparse(abs_u).path.lower()
            if direct_ts_ok and not is_sub_m3u8 and abs_u.startswith("https://"):
                out.append(abs_u)
            else:
                out.append(wrap(abs_u, ref))
    return Response("\n".join(out), content_type="application/vnd.apple.mpegurl",
                    headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})


@app.route("/proxy", methods=["GET", "HEAD"])
def proxy():
    """转发 m3u8 / 子清单 / TS 分片 / MP4 流。支持 Range 分片与流式转发，自动维护网盘鉴权 Cookie。"""
    import urllib.parse as up
    u = request.args.get("u")
    hpp_ref = ""
    if u and u.startswith("hpp_play://"):
        import juchang8_hpp as HPP
        _hr = HPP.resolve_play_url(u)
        if not _hr or not _hr.get("ok") or not _hr.get("url"):
            return "hpp resolve failed", 502
        u = _hr["url"]
        hpp_ref = _hr.get("referer") or ""
    if not u or not u.startswith("http"):
        return "bad u", 400
    pu = up.urlparse(u)
    if not pu.netloc:
        return "bad u", 400
    ref = request.args.get("ref") or hpp_ref or (pu.scheme + "://" + pu.netloc + "/")

    h, qu_pan = _pan_proxy_headers(u, ref, range_hdr=request.headers.get("Range"))

    # 支持 HEAD 快速嗅探探针
    if request.method == "HEAD":
        try:
            r = _sess.head(u, headers=h, timeout=15, allow_redirects=True)
            _sync_pan_resp_cookie(qu_pan, r)
            resp = Response("", status=r.status_code)
            for fwd in ("Content-Range", "Accept-Ranges", "Content-Length", "Content-Type"):
                if fwd in r.headers:
                    resp.headers[fwd] = r.headers[fwd]
            resp.headers["Access-Control-Allow-Origin"] = "*"
            resp.headers["Cache-Control"] = "no-store"
            return resp
        except Exception:
            return Response("", status=200, headers={"Access-Control-Allow-Origin": "*"})

    is_m3u8_url = ".m3u8" in pu.path.lower() or "m3u8" in request.args.get("format", "").lower()
    if is_m3u8_url:
        return proxy_m3u8_directly(u, ref)

    try:
        r = _sess.get(u, headers=h, timeout=30, allow_redirects=True, stream=True)
    except Exception as e:
        return "upstream error %s" % e, 502

    _sync_pan_resp_cookie(qu_pan, r)

    if qu_pan and r.status_code in (403, 412):
        print(f"[KanjuPan] {qu_pan} CDN 返回 HTTP {r.status_code} (/proxy): {u[:90]}")

    ct = (r.headers.get("Content-Type") or "").lower()
    if "mpegurl" in ct:
        r.close()
        return proxy_m3u8_directly(u, ref)

    hdr = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "*",
        "Cache-Control": "no-store"
    }
    for fwd in ("Content-Range", "Accept-Ranges", "Content-Length", "Content-Type"):
        if fwd in r.headers:
            hdr[fwd] = r.headers[fwd]

    def gen():
        try:
            for chunk in r.iter_content(262144):
                if chunk:
                    yield chunk
        finally:
            r.close()
    return Response(gen(), status=r.status_code, headers=hdr)


# ===== 改善型方案三：车机专属服务端极速转推流引擎 (行车免黑屏 + 零卡顿) =====
_car_duration_cache = {}


def _find_bin(name):
    # 1. 系统 PATH 检索
    p = shutil.which(name)
    if p:
        return p

    # 2. 常见 Linux / Mac / 容器系统路径及本地项目目录
    cand_dirs = [
        "/usr/bin",
        "/usr/local/bin",
        "/bin",
        "/snap/bin",
        "/opt/homebrew/bin",
        os.path.join(HERE, "bin")
    ]
    for d in cand_dirs:
        cand = os.path.join(d, name)
        if os.path.exists(cand) and os.access(cand, os.X_OK):
            return cand

    # 3. 如果是 ffmpeg，尝试从 imageio_ffmpeg 预编译静态库直接提取开箱即用的跨平台二进制
    if name == "ffmpeg":
        try:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and os.path.exists(exe) and os.access(exe, os.X_OK):
                return exe
        except Exception:
            pass

    return name


def _ensure_ffmpeg():
    """检测环境 FFmpeg（方案A采用客户端硬解，服务端无需强制安装）"""
    bin_path = _find_bin("ffmpeg")
    if shutil.which(bin_path) or (os.path.exists(bin_path) and os.access(bin_path, os.X_OK)):
        return bin_path
    return "ffmpeg"


def _resolve_stream_target(raw_u):
    """把 /proxy?u=... 彻底还原为目标真实 URL，并生成反盗链请求头（含 115 / 夸克 / UC UA 与 Cookie），杜绝本地死锁回环"""
    u = (raw_u or "").strip()
    saved_ref = ""
    while "/proxy?" in u:
        parsed = urllib.parse.urlparse(u)
        qs = urllib.parse.parse_qs(parsed.query)
        if not saved_ref and "ref" in qs and qs["ref"]:
            saved_ref = qs["ref"][0].strip()
        if "u" in qs and qs["u"]:
            u = qs["u"][0].strip()
        else:
            break

    if u.startswith("//"):
        u = "https:" + u

    pu = urllib.parse.urlparse(u)
    ref = saved_ref or (pu.scheme + "://" + pu.netloc + "/" if pu.netloc else "")
    h_map, _ = _pan_proxy_headers(u, ref)
    headers = []
    for k in ("User-Agent", "Referer", "Origin", "Cookie"):
        if h_map.get(k):
            headers.append(f"{k}: {h_map[k]}")

    header_str = "\r\n".join(headers) + "\r\n"
    return u, header_str


@app.route("/car_stream/duration", methods=["GET"])
def car_stream_duration():
    """快速获取视频真实时长，支持前端精确进度条与拖拽跳转"""
    raw_u = request.args.get("u", "").strip()
    if not raw_u:
        return jsonify({"ok": False, "error": "missing u"}), 400
    if raw_u in _car_duration_cache:
        return jsonify({"ok": True, "duration": _car_duration_cache[raw_u]})

    target, header_str = _resolve_stream_target(raw_u)
    dur = 0.0

    # 1. 优先尝试 ffprobe 极速获取
    ffprobe_bin = _find_bin("ffprobe")
    if shutil.which(ffprobe_bin) or (os.path.exists(ffprobe_bin) and os.access(ffprobe_bin, os.X_OK)):
        try:
            cmd = [ffprobe_bin, "-v", "error"]
            if target.startswith("http://") or target.startswith("https://"):
                cmd += ["-headers", header_str]
            cmd += [
                "-analyzeduration", "1000000", "-probesize", "1000000",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                target
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=6)
            dur = float(res.stdout.strip())
        except Exception:
            dur = 0.0

    # 2. 若 ffprobe 不可用，无缝降级为 ffmpeg -i 探测
    if dur <= 0:
        ffmpeg_bin = _find_bin("ffmpeg")
        if not shutil.which(ffmpeg_bin) and not os.path.exists(ffmpeg_bin):
            ffmpeg_bin = _ensure_ffmpeg()
        if shutil.which(ffmpeg_bin) or (os.path.exists(ffmpeg_bin) and os.access(ffmpeg_bin, os.X_OK)):
            try:
                cmd = [ffmpeg_bin, "-nostdin", "-loglevel", "info"]
                if target.startswith("http://") or target.startswith("https://"):
                    cmd += ["-headers", header_str]
                cmd += ["-analyzeduration", "1000000", "-probesize", "1000000", "-i", target]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=6)
                m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr)
                if m:
                    h, mins, s = float(m.group(1)), float(m.group(2)), float(m.group(3))
                    dur = h * 3600 + mins * 60 + s
            except Exception:
                dur = 0.0

    if dur > 0:
        _car_duration_cache[raw_u] = dur
        return jsonify({"ok": True, "duration": dur})
    return jsonify({"ok": True, "duration": 0})


@app.route("/car_stream/audio", methods=["GET"])
def car_stream_audio():
    """实时音频推流：转出标准 MP3 流由 <audio> 标签原生播放，100% 规避车机行车视频黑屏拦截"""
    raw_u = request.args.get("u", "").strip()
    if not raw_u:
        return "missing u", 400
    try:
        ss = max(0.0, float(request.args.get("ss", 0)))
    except Exception:
        ss = 0.0

    ffmpeg_bin = _find_bin("ffmpeg")
    if not shutil.which(ffmpeg_bin) and not os.path.exists(ffmpeg_bin):
        ffmpeg_bin = _ensure_ffmpeg()
    if not shutil.which(ffmpeg_bin) and not os.path.exists(ffmpeg_bin):
        return jsonify({"ok": False, "error": "ffmpeg_not_found", "message": "服务端未安装 FFmpeg，请执行: pip install imageio-ffmpeg 或 apt install -y ffmpeg"}), 503

    target, header_str = _resolve_stream_target(raw_u)

    cmd = [ffmpeg_bin, "-nostdin", "-loglevel", "error"]
    if target.startswith("http://") or target.startswith("https://"):
        cmd += ["-headers", header_str]
    cmd += ["-analyzeduration", "1000000", "-probesize", "1000000"]
    if ss > 0:
        cmd += ["-ss", str(ss)]
    cmd += [
        "-i", target,
        "-vn",
        "-c:a", "libmp3lame",
        "-b:a", "128k",
        "-f", "mp3",
        "pipe:1"
    ]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)

    def gen():
        read_fn = getattr(proc.stdout, "read1", proc.stdout.read)
        try:
            while True:
                chunk = read_fn(16384)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                proc.terminate()
                proc.kill()
            except Exception:
                pass

    return Response(gen(), content_type="audio/mpeg", headers={
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no"
    })


@app.route("/car_stream/video", methods=["GET"])
def car_stream_video():
    """实时视频帧流：抽取低码率 25FPS 极速 JPEG 帧，配合 12-byte PTS 时间戳包直推 Canvas，杜绝卡顿"""
    raw_u = request.args.get("u", "").strip()
    if not raw_u:
        return "missing u", 400
    try:
        ss = max(0.0, float(request.args.get("ss", 0)))
    except Exception:
        ss = 0.0

    ffmpeg_bin = _find_bin("ffmpeg")
    if not shutil.which(ffmpeg_bin) and not os.path.exists(ffmpeg_bin):
        ffmpeg_bin = _ensure_ffmpeg()
    if not shutil.which(ffmpeg_bin) and not os.path.exists(ffmpeg_bin):
        return jsonify({"ok": False, "error": "ffmpeg_not_found", "message": "服务端未安装 FFmpeg，请执行: pip install imageio-ffmpeg 或 apt install -y ffmpeg"}), 503

    q_mode = request.args.get("q", "720p").lower()
    if q_mode == "480p":
        scale = "scale=-2:480"
        q_val = "9"
    else:
        scale = "scale=-2:720"
        q_val = "8"

    target, header_str = _resolve_stream_target(raw_u)

    # 电影级 20 FPS 流畅节拍 + YUV420P 紧凑采样，网络带宽从 9Mbps 大降至 3~4Mbps，杜绝网络微卡顿
    target_fps = 20
    frame_interval = 1.0 / target_fps

    cmd = [ffmpeg_bin, "-nostdin", "-loglevel", "error"]
    if target.startswith("http://") or target.startswith("https://"):
        cmd += ["-headers", header_str]
    cmd += ["-analyzeduration", "1000000", "-probesize", "1000000"]
    if ss > 0:
        cmd += ["-ss", str(ss)]
    cmd += [
        "-i", target,
        "-an",
        "-vf", scale,
        "-r", str(target_fps),
        "-pix_fmt", "yuvj420p",
        "-q:v", q_val,
        "-threads", "2",
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "pipe:1"
    ]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)

    def gen():
        buf = bytearray()
        frame_idx = 0
        read_fn = getattr(proc.stdout, "read1", proc.stdout.read)
        try:
            while True:
                chunk = read_fn(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    soi = buf.find(b"\xff\xd8")
                    if soi == -1:
                        if len(buf) > 1:
                            del buf[:-1]
                        break
                    eoi = buf.find(b"\xff\xd9", soi + 2)
                    if eoi == -1:
                        if soi > 0:
                            del buf[:soi]
                        break
                    frame_data = buf[soi:eoi+2]
                    del buf[:eoi+2]

                    pts = ss + (frame_idx * frame_interval)
                    frame_idx += 1

                    # 12-byte header: Magic 'JGFR' (4B) + PTS float32 (4B) + Length uint32 (4B)
                    header = b"JGFR" + struct.pack(">fI", pts, len(frame_data))
                    yield header + frame_data
        finally:
            try:
                proc.terminate()
                proc.kill()
            except Exception:
                pass

    return Response(gen(), content_type="application/octet-stream", headers={
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no"
    })


# ===== 扩展接口 v2 =====
KIND_MAP = {"tv": "series", "teleplay": "series", "drama": "series",
            "film": "movie", "moving": "movie"}
VALID_KINDS = ("movie", "series", "anime", "variety", "short_drama")


def _norm_kind(k):
    k = (k or "all").strip()
    return KIND_MAP.get(k, k)


def _cards_of(d):
    out = []
    for c in (d.get("cards") or d.get("items") or d.get("results") or []):
        if not isinstance(c, dict):
            continue
        out.append({"id": c.get("id") or c.get("catalog_id"),
                    "title": c.get("title"),
                    "year": c.get("year"),
                    "area": c.get("area"),
                    "genres": (c.get("genres") or [])[:3],
                    "poster": c.get("poster_url") or c.get("poster"),
                    "backdrop": c.get("backdrop_url"),
                    "kind": c.get("content_kind") or c.get("kind"),
                    "remarks": c.get("remarks"),
                    "updated_at": c.get("updated_at") or c.get("published_at"),
                    "episode_count": c.get("episode_count") or c.get("episodes_count"),
                    "rating": c.get("rating") or c.get("score"),
                    "heat": c.get("heat_value"),
                    "plays": c.get("playback_count")})
    return out


@app.route("/api/browse")
def api_browse():
    """完整浏览：kind + genre/area/language/year/status/orientation + sort + window + page"""
    kind = _norm_kind(request.args.get("kind", "all"))
    page = request.args.get("page", "1")
    sort = request.args.get("sort", "") or "heat_desc"
    window = request.args.get("window", "")
    qs = ([] if kind == "all" else ["kind=" + urllib.parse.quote(kind)])
    qs += ["page=" + urllib.parse.quote(page),
           "limit=" + urllib.parse.quote(request.args.get("limit", "24")), "scope=public"]
    for p in ("genre", "area", "language", "status", "orientation",
              "year", "year_gte", "year_lte"):
        v = request.args.get(p, "")
        if v:
            qs.append(p + "=" + urllib.parse.quote(v))
    if sort:
        qs.append("sort=" + urllib.parse.quote(sort))
    if window:
        qs.append("window=" + urllib.parse.quote(window))
    path = "/v1/browse/catalog?" + "&".join(qs)
    d, err = api_get(path, cache_key="brw_" + hashlib.md5(path.encode()).hexdigest(), ttl=300)
    if err:
        # 带筛选失败时退回不带筛选，保证页面不空
        qs2 = ([] if kind == "all" else ["kind=" + urllib.parse.quote(kind)])
        qs2 += ["page=" + urllib.parse.quote(page), "limit=24", "scope=public", "sort=heat_desc"]
        d, err = api_get("/v1/browse/catalog?" + "&".join(qs2),
                         cache_key="brw_" + hashlib.md5("&".join(qs2).encode()).hexdigest(), ttl=300)
    if err:
        return jsonify({"ok": False, "error": err, "items": [], "kind": kind, "page": page}), 502
    items = _cards_of(d)
    return jsonify({"ok": True, "kind": kind, "page": page, "items": items,
                    "total": d.get("total"), "has_more": bool(d.get("has_more"))})


@app.route("/api/catalog_ui")
def api_catalog_ui():
    """原站 bootstrap.catalog_ui：7 个频道 + 5 套筛选契约（分类/地区/语言/年份/状态/形式/排序）"""
    b, err = api_get("/v1/runtime/bootstrap",
                     cache_key="bootstrap_ui", ttl=3600)
    if err or not b:
        cf = os.path.join(CACHE_DIR, "bootstrap.json")
        if os.path.exists(cf):
            try:
                b = json.load(open(cf, encoding="utf-8"))
            except Exception:
                b = None
    if not b:
        return jsonify({"ok": False, "error": err or "无 bootstrap", "channels": [], "catalogs": []}), 502
    ui = b.get("catalog_ui") or {}
    cat = {}
    for c in (ui.get("catalogs") or []):
        if isinstance(c, dict) and c.get("kind"):
            cat[c["kind"]] = c
    # 把 disabled 的选项标出来（原站 status/orientation 就是 disabled）
    return jsonify({"ok": True, "version": ui.get("version"),
                    "channels": ui.get("channels") or [], "catalogs": cat})


@app.route("/api/calendar")
def api_calendar():
    """更新日历：按 updated_at / 年份归类最近更新的片"""
    d, err = api_get("/v1/browse/catalog?page=1&limit=60&scope=public&sort=updated_desc",
                     cache_key="cal_upd", ttl=600)
    if err:
        return jsonify({"ok": False, "error": err, "days": []}), 502
    items = _cards_of(d)
    days = {}
    for it in items:
        up = it.get("remarks") or ""
        days.setdefault(up[:10] if up else "近期", []).append(it)
    out = [{"day": k, "items": v} for k, v in days.items()]
    return jsonify({"ok": True, "days": out, "total": len(items)})


@app.route("/api/rank")
def api_rank():
    hot = request.args.get("hot_list_key") or request.args.get("key") or "hot"
    path = "/v1/browse/catalog?hot_list_key=" + urllib.parse.quote(hot) + \
           "&page=1&limit=30&scope=public&sort=" + urllib.parse.quote(request.args.get("sort", "hot"))
    d, err = api_get(path, cache_key="rank_" + hot, ttl=600)
    if err:
        path = "/v1/browse/catalog?page=1&limit=30&scope=public"
        d, err = api_get(path, cache_key="rank_default", ttl=600)
    if err:
        return jsonify({"ok": False, "error": err, "items": []}), 502
    items = _cards_of(d)
    for i, it in enumerate(items):
        it["rank"] = i + 1
    return jsonify({"ok": True, "hot_list_key": hot, "items": items})


@app.route("/api/hotwords")
def api_hotwords():
    """热词联想：KANJU_HOTWORDS_V2 —— 上游 /v1/suggest 的 suggestions[].label / prompt"""
    words = []
    for probe in ("\u5ac1", "\u5c0f", "\u73b0", "\u57ce"):
        d2, e2 = api_get("/v1/suggest?query=" + urllib.parse.quote(probe) + "&limit=12&scope=public",
                         cache_key="hw2_" + probe, ttl=1800)
        if e2:
            continue
        for it in (d2.get("suggestions") or d2.get("items") or d2.get("results") or []):
            if isinstance(it, dict):
                t = it.get("label") or it.get("prompt") or it.get("title")
            else:
                t = str(it)
            if t and 1 < len(t) < 24:
                words.append(t)
        if len(words) >= 12:
            break
    seen, out = set(), []
    for w in words:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return jsonify({"ok": True, "words": out[:16]})


@app.route("/api/suggest")
def api_suggest():
    """KANJU_SUGGEST_FIX: query= 参数，title 取 label，id 取 target.variant_id"""
    q = (request.args.get("query") or request.args.get("q") or "").strip()
    if not q:
        return jsonify({"ok": True, "items": [], "titles": []})
    d, err = api_get("/v1/suggest?query=" + urllib.parse.quote(q) + "&limit=12&scope=public",
                     cache_key="sg2_" + hashlib.md5(q.encode()).hexdigest(), ttl=900)
    if err:
        return jsonify({"ok": False, "error": err, "items": [], "titles": []})
    raw = d.get("items") or d.get("results") or d.get("suggestions") or []
    items, titles = [], []
    for it in raw:
        if isinstance(it, dict):
            tgt = it.get("target") or {}
            title = it.get("label") or it.get("title") or it.get("prompt")
            items.append({"id": tgt.get("variant_id") or it.get("catalog_id") or it.get("id"),
                          "cid": tgt.get("variant_id"),
                          "title": title, "label": title,
                          "subtitle": it.get("subtitle"),
                          "playable": tgt.get("direct_playable")})
            if title:
                titles.append(title)
        elif isinstance(it, str):
            titles.append(it)
    return jsonify({"ok": True, "q": q, "items": items, "titles": titles})


# ================= JUCHANG8_MEMBER_ROUTES =================
# 剧场8 (juchang8.com) 会员系统：注册 / 登录 / 登出 / 我 / 收藏 / 历史 / 18+ 偏好 / 午夜剧场 / 全站管理
import juchang8_member as KM
import juchang8_plus as KP
import juchang8_collector as KC
import juchang8_pan as KPAN
import juchang8_dian115 as KD115
import juchang8_quark as KQ
KP.init_plus()
KC.init_collector_db()
KPAN.init_pan_db()
KQ.init_quark_hub_db()

COOKIE = "juchang8_sid"


def _sid():
    return request.cookies.get("juchang8_sid") or request.cookies.get("ai_movie_session") or request.cookies.get("kj_sid") or request.cookies.get(COOKIE) or (request.headers.get("X-Juchang8-Sid") or request.headers.get("X-KJ-Sid") or "")


def _me():
    u = KM.user_by_session(_sid())
    if u:
        return u
    # 仅允许本机回环（tvcast 内部请求）通过 X-TV-Uid 透传已配对电视所属的本地账号，确保 TV 端与网页端共享同一 4K 权限体系
    if request.remote_addr in ("127.0.0.1", "::1"):
        tv_uid = (request.headers.get("X-TV-Uid") or "").strip()
        if tv_uid.isdigit():
            return KM.user_by_id(int(tv_uid))
    return None


def _need_login():
    return jsonify({"ok": False, "error": "请先登录", "code": "login_required"}), 401


def _set_sid(resp, sid, days=30):
    resp.set_cookie(COOKIE, sid, max_age=days * 86400, httponly=True, samesite="Lax")
    resp.set_cookie("juchang8_sid", sid, max_age=days * 86400, httponly=True, samesite="Lax")
    resp.set_cookie("ai_movie_session", sid, max_age=days * 86400, httponly=True, samesite="Lax")
    resp.set_cookie("kj_sid", sid, max_age=days * 86400, httponly=True, samesite="Lax")
    return resp


_NATIVE_JWT_PROTOCOL = "aimovie.native-auth.project-jwt.v1"
_NATIVE_JWT_AUD = "aimovie-native-project-jwt-v1"
_NATIVE_JWT_PID = "juchang8"


def _b64url_enc(data: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_dec(s: str) -> bytes:
    import base64
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _sign_native_project_jwt(user_id: str, sid: str = "", project_id: str = _NATIVE_JWT_PID) -> str:
    now = int(time.time())
    hdr = _b64url_enc(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    pay = _b64url_enc(json.dumps({
        "iss": "aimovie",
        "aud": _NATIVE_JWT_AUD,
        "ver": 1,
        "sub": user_id,
        "pid": project_id,
        "sid": sid,
        "iat": now,
        "exp": now + 30 * 86400,
    }, separators=(",", ":")).encode("utf-8"))
    secret = (os.environ.get("JWT_SECRET") or "juchang8-native-jwt-key-2026").encode("utf-8")
    sig = _b64url_enc(hmac.new(secret, f"{hdr}.{pay}".encode("ascii"), hashlib.sha256).digest())
    return f"{hdr}.{pay}.{sig}"


def _verify_native_project_jwt(tok: str):
    try:
        parts = (tok or "").strip().split(".")
        if len(parts) != 3:
            return None
        hdr, pay, sig = parts
        secret = (os.environ.get("JWT_SECRET") or "juchang8-native-jwt-key-2026").encode("utf-8")
        expect = _b64url_enc(hmac.new(secret, f"{hdr}.{pay}".encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expect):
            return None
        data = json.loads(_b64url_dec(pay).decode("utf-8"))
        if data.get("iss") != "aimovie" or data.get("aud") != _NATIVE_JWT_AUD:
            return None
        if int(data.get("exp") or 0) < int(time.time()):
            return None
        return data
    except Exception:
        return None


@app.route("/auth/native-project-jwt/v1/<action>", methods=["POST", "OPTIONS"])
def api_native_project_jwt(action):
    """原生 iOS / Android App (H5Shell / NativeBridge) 登录、注册、验证码与 WebView 会话换取接口"""
    origin = request.headers.get("Origin")
    def _cors(resp):
        if origin:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Access-Control-Allow-Credentials"] = "true"
        else:
            resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, Accept, Cache-Control, Sec-AI-Movie-Native-Auth"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    if request.method == "OPTIONS":
        return _cors(Response("", status=204))

    d = request.get_json(silent=True) or {}

    if action == "captcha":
        cid, svg, exp = KM.create_captcha()
        resp = jsonify({"challenge_id": cid, "image_svg": svg, "expires_at": exp})
        resp.status_code = 201
        return _cors(resp)

    if action == "login":
        acc = (d.get("account") or d.get("username") or "").strip()
        pwd = d.get("password") or ""
        u, err = KM.verify_user(acc, pwd)
        if err or not u:
            return _cors(jsonify({"error": "native_project_jwt_credentials_invalid", "message": err or "账号或密码错误"})), 401
        sid = KM.new_session(u["id"])
        uid_str = f"usr_{u['id']}"
        njwt = _sign_native_project_jwt(uid_str, sid=sid)
        resp = jsonify({
            "ok": True,
            "authProtocol": _NATIVE_JWT_PROTOCOL,
            "native_jwt": njwt,
            "user_id": uid_str,
            "project_id": _NATIVE_JWT_PID,
            "id": uid_str,
            "account": u["account"],
            "display_name": u.get("nickname") or u["account"],
            "authenticated": True,
        })
        _set_sid(resp, sid)
        return _cors(resp)

    if action == "register":
        acc = (d.get("account") or d.get("username") or "").strip()
        pwd = d.get("password") or ""
        inv = (d.get("invite_code") or d.get("invite") or "").strip()
        c_obj = d.get("captcha") or {}
        cid = (c_obj.get("challenge_id") or d.get("challenge_id") or "").strip()
        ans = (c_obj.get("answer") or d.get("captcha_answer") or "").strip()
        if cid and not KM.verify_captcha(cid, ans):
            return _cors(jsonify({"error": "native_project_jwt_captcha_invalid", "message": "验证码不正确或已过期"})), 400
        if len(acc) < 3 or len(pwd) < 6:
            return _cors(jsonify({"error": "native_project_jwt_input_invalid", "message": "账号至少 3 位，密码至少 6 位"})), 400
        inv_create = inv
        if inv and inv.upper() not in KM.INVITE_CODES and KP.invite_code_owner(inv):
            inv_create = "KANJU2026"
        u, err = KM.create_user(acc, pwd, invite_code=inv_create, nickname=acc)
        if err or not u:
            code = "native_project_jwt_already_registered" if (err and ("已存在" in err or "已被" in err)) else "native_project_jwt_input_invalid"
            return _cors(jsonify({"error": code, "message": err or "注册失败"})), 400
        if inv:
            KP.invite_bind(u["id"], inv)
        sid = KM.new_session(u["id"])
        uid_str = f"usr_{u['id']}"
        njwt = _sign_native_project_jwt(uid_str, sid=sid)
        resp = jsonify({
            "ok": True,
            "authProtocol": _NATIVE_JWT_PROTOCOL,
            "native_jwt": njwt,
            "user_id": uid_str,
            "project_id": _NATIVE_JWT_PID,
            "id": uid_str,
            "account": u["account"],
            "display_name": u.get("nickname") or u["account"],
            "authenticated": True,
        })
        resp.status_code = 201
        _set_sid(resp, sid)
        return _cors(resp)

    if action == "guest":
        gid = f"guest_{secrets.token_hex(6)}"
        njwt = _sign_native_project_jwt(gid, sid="")
        return _cors(jsonify({
            "ok": True,
            "authProtocol": _NATIVE_JWT_PROTOCOL,
            "native_jwt": njwt,
            "user_id": gid,
            "project_id": _NATIVE_JWT_PID,
            "authenticated": False,
        }))

    if action == "bootstrap":
        auth_h = (request.headers.get("Authorization") or "").strip()
        tok = auth_h[7:].strip() if auth_h.lower().startswith("bearer ") else (d.get("native_jwt") or "")
        payload = _verify_native_project_jwt(tok)
        if not payload:
            return _cors(jsonify({"error": "native_project_jwt_token_invalid", "message": "原生会话凭证无效或已过期"})), 401
        sid = payload.get("sid") or ""
        resp = jsonify({
            "ok": True,
            "authProtocol": _NATIVE_JWT_PROTOCOL,
            "status": "ready",
            "user_id": payload["sub"],
            "project_id": payload["pid"],
        })
        if sid:
            _set_sid(resp, sid)
        return _cors(resp)

    if action == "logout":
        KM.drop_session(_sid())
        resp = jsonify({"ok": True, "authProtocol": _NATIVE_JWT_PROTOCOL, "authenticated": False})
        resp.delete_cookie(COOKIE)
        resp.delete_cookie("ai_movie_session")
        return _cors(resp)

    return _cors(jsonify({"error": "native_project_jwt_unavailable", "message": f"未知操作: {action}"})), 404


@app.route("/api/auth/register", methods=["POST"])
def api_register():
    d = request.get_json(silent=True) or request.form
    acc = (d.get("account") or d.get("username") or "").strip()
    pwd = d.get("password") or ""
    inv = (d.get("invite_code") or d.get("invite") or "").strip()
    nick = (d.get("nickname") or "").strip()
    if len(acc) < 4:
        return jsonify({"ok": False, "error": "账号至少 4 位"}), 400
    if len(pwd) < 6:
        return jsonify({"ok": False, "error": "密码至少 6 位"}), 400
    phone = (d.get("phone") or "").strip()
    if phone:
        if not KP.sms_verify(phone, (d.get("sms_code") or "").strip()):
            return jsonify({"ok": False, "error": "短信验证码不正确或已过期"}), 400
    inv_create = inv
    if inv and inv.upper() not in KM.INVITE_CODES and KP.invite_code_owner(inv):
        inv_create = "KANJU2026"  # 个人邀请码有效：先用系统码建号，再绑定邀请关系
    u, err = KM.create_user(acc, pwd, invite_code=inv_create, nickname=nick)
    if err or not u:
        return jsonify({"ok": False, "error": err or "注册失败"}), 400
    if phone:
        KP.set_phone(u["id"], phone)
    if inv:
        KP.invite_bind(u["id"], inv)
    sid = KM.new_session(u["id"])
    u = KM.user_by_session(sid) or u
    return _set_sid(jsonify({"ok": True, "user": KM.public_user(u), "sid": sid}), sid)


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    d = request.get_json(silent=True) or request.form
    acc = (d.get("account") or d.get("username") or "").strip()
    pwd = d.get("password") or ""
    u, err = KM.verify_user(acc, pwd)
    if err or not u:
        return jsonify({"ok": False, "error": err or "账号或密码错误"}), 401
    sid = KM.new_session(u["id"])
    return _set_sid(jsonify({"ok": True, "user": KM.public_user(u), "sid": sid}), sid)


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    KM.drop_session(_sid())
    r = jsonify({"ok": True})
    r.delete_cookie(COOKIE)
    return r


@app.route("/api/auth/me")
def api_me():
    u = _me()
    if not u:
        return jsonify({"ok": True, "user": None, "logged_in": False})
    return jsonify({"ok": True, "user": KM.public_user(u), "logged_in": True})


@app.route("/api/auth/adult", methods=["POST"])
def api_adult():
    u = _me()
    if not u:
        return _need_login()
    d = request.get_json(silent=True) or request.form
    on = d.get("adult_confirmed")
    on = True if on is None else bool(on)
    KM.set_adult(u["id"], on)
    KM.midnight_log(u["id"], "adult_confirm" if on else "adult_revoke")
    u2 = _me()
    return jsonify({"ok": True, "user": KM.public_user(u2)})


# ---------------- 收藏 ----------------
@app.route("/api/fav", methods=["GET", "POST", "DELETE"])
def api_fav():
    u = _me()
    if not u:
        return _need_login()
    if request.method == "GET":
        return jsonify({"ok": True, "items": KM.fav_list(u["id"])})
    d = request.get_json(silent=True) or request.form
    cid = str(d.get("cid") or d.get("id") or "").strip()
    if not cid:
        return jsonify({"ok": False, "error": "缺 cid"}), 400
    if request.method == "POST":
        KM.fav_add(u["id"], cid, d.get("title") or "", d.get("poster") or "")
        return jsonify({"ok": True, "has": True})
    KM.fav_del(u["id"], cid)
    return jsonify({"ok": True, "has": False})


# ---------------- 历史 ----------------
@app.route("/api/history", methods=["GET", "POST", "DELETE"])
def api_history():
    u = _me()
    if not u:
        return _need_login()
    if request.method == "GET":
        return jsonify({"ok": True, "items": KM.hist_list(u["id"])})
    if request.method == "DELETE":
        d = request.get_json(silent=True) or {}
        KM.hist_del(u["id"], d.get("cid"))
        return jsonify({"ok": True})
    d = request.get_json(silent=True) or request.form
    cid = str(d.get("cid") or d.get("id") or "").strip()
    if not cid:
        return jsonify({"ok": False, "error": "缺 cid"}), 400
    KM.hist_put(u["id"], cid, d.get("title") or "", d.get("poster") or "",
                d.get("episode") or "", d.get("position") or 0, d.get("duration") or 0,
                line_id=d.get("line_id") or d.get("lineId") or "",
                line_label=d.get("line_label") or d.get("lineLabel") or "",
                play_from=d.get("play_from") or d.get("playFrom") or "",
                pan_pwd_id=d.get("pan_pwd_id") or d.get("panPwdId") or "")
    return jsonify({"ok": True})


# ---------------- 18+ 午夜剧场 ----------------
MIDNIGHT_TAGS = ("午夜", "剧场", "18+", "成人", "情色", "深夜", "限制级")


@app.route("/midnight-theater")
def midnight_theater():
    if request.args.get("legacy") == "1":
        return send_from_directory(os.path.join(HERE, "static"), "midnight.html")
    return send_from_directory(os.path.join(HERE, "static"), "index.html")


@app.route("/api/midnight/img", methods=["GET"])
def api_midnight_img():
    """透明解密成人短剧加密图床封面（如黄果短剧 AES-128-CBC 封面），缓存 24 小时"""
    u = (request.args.get("u") or "").strip()
    k = (request.args.get("k") or "").strip().lower()
    if not u.startswith("http"):
        return Response(b"", status=400)
    try:
        import juchang8_hpp as HPP
        ref = "https://huangguoai.com/" if k == "huangguo" else "https://chengguodj.com/"
        r = _rq.get(u, headers={"User-Agent": UA, "Referer": ref}, timeout=10, verify=False)
        if r.status_code != 200 or not r.content:
            return Response(b"", status=404)
        if k == "huangguo":
            plain, ctype = HPP.decrypt_huangguo_image(r.content)
        else:
            plain, ctype = r.content, r.headers.get("Content-Type", "image/jpeg")
        resp = Response(plain, status=200, content_type=ctype)
        resp.headers["Cache-Control"] = "public, max-age=86400"
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp
    except Exception:
        return Response(b"", status=502)


@app.route("/api/midnight/sources/access", methods=["GET"])
def api_midnight_sources_access():
    """检查当前登录用户是否拥有午夜剧场「片源」专属权限，并返回已启用的成人采集源列表"""
    u = _me()
    allowed = KM.user_can_adult_source(u)
    if not allowed:
        return jsonify({"ok": True, "allowed": False, "sources": []})
    srcs = [
        {"id": s["id"], "name": s["name"], "is_4k": int(s.get("is_4k") or 0), "latency_ms": s.get("latency_ms", -1)}
        for s in KC.list_sources(include_disabled=False, adult_only=True)
    ]
    return jsonify({"ok": True, "allowed": True, "sources": srcs})


@app.route("/api/midnight/sources/<int:sid>/categories", methods=["GET"])
def api_midnight_source_categories(sid):
    if not KM.user_can_adult_source(_me()):
        return jsonify({"ok": False, "error": "无权限访问午夜片源，请联系管理员开通"}), 403
    return jsonify({"ok": True, "categories": KC.get_source_categories(sid)})


@app.route("/api/midnight/sources/<int:sid>/browse", methods=["GET"])
def api_midnight_source_browse(sid):
    if not KM.user_can_adult_source(_me()):
        return jsonify({"ok": False, "error": "无权限访问午夜片源，请联系管理员开通"}), 403
    q = (request.args.get("q") or "").strip()
    tid = (request.args.get("t") or "").strip()
    pg = max(1, int(request.args.get("page") or 1))
    refresh = request.args.get("refresh") == "1"
    res = KC.browse_single_source(sid, q=q, type_id=tid, page=pg, timeout=18, force_refresh=refresh)
    return jsonify(res), (200 if res.get("ok") else 502)


@app.route("/api/midnight/sources/<int:sid>/play", methods=["POST"])
def api_midnight_source_play(sid):
    u = _me()
    if not KM.user_can_adult_source(u):
        return jsonify({"ok": False, "error": "无权限访问午夜片源，请联系管理员开通"}), 403
    d = request.get_json(silent=True) or {}
    vod_id = str(d.get("vod_id") or "").strip()
    if not vod_id:
        return jsonify({"ok": False, "error": "缺少 vod_id"}), 400
    res_m, err_m = KM.charge_midnight_movie(u["id"], f"col_adult_{sid}_{vod_id}")
    if err_m:
        return jsonify({"ok": False, "error": err_m}), 402
    return jsonify({"ok": True, **(res_m or {})})


@app.route("/api/midnight/state")
def api_midnight_state():
    """照原站：游客 locked，登录但未确认年龄 locked_need_adult，两者都过才 unlocked"""
    u = _me()
    if not u:
        return jsonify({"ok": True, "state": "locked", "reason": "midnight_session_required",
                        "message": "请登录后进入午夜剧场", "logged_in": False})
    if not u.get("adult_confirmed"):
        return jsonify({"ok": True, "state": "locked", "reason": "adult_confirm_required",
                        "message": "请先确认您已满 18 岁", "logged_in": True,
                        "user": KM.public_user(u)})
    return jsonify({"ok": True, "state": "unlocked", "logged_in": True,
                    "user": KM.public_user(u)})


@app.route("/api/midnight/feed")
def api_midnight_feed():
    u = _me()
    if not u:
        return jsonify({"ok": False, "error": "请登录后进入午夜剧场",
                        "code": "midnight_session_required"}), 401
    if not u.get("adult_confirmed"):
        return jsonify({"ok": False, "error": "请先确认您已满 18 岁",
                        "code": "adult_confirm_required"}), 403
    KM.midnight_log(u["id"], "enter")
    items, seen = [], set()
    for kw in ("午夜剧场", "深夜剧场", "午夜", "深夜", "伦理", "情", "欲"):
        d, err = api_get("/v1/search?query=" + urllib.parse.quote(kw) + "&limit=24&scope=public",
                         cache_key="mn_" + kw, ttl=1800)
        if err:
            continue
        cards = _cards_of(d)
        for c in cards:
            cid = c.get("catalog_id") or c.get("id")
            if cid and cid not in seen:
                seen.add(cid)
                items.append(c)
    return jsonify({"ok": True, "state": "unlocked", "items": items[:36],
                    "count": len(items[:36])})



# ---------------- 扩展系统（kanju_plus，对照 kanju45.com 补齐） ----------------

@app.route("/api/auth/sms/send", methods=["POST"])
def api_sms_send():
    d = request.get_json(silent=True) or request.form
    phone = (d.get("phone") or "").strip()
    if len(phone) < 6:
        return jsonify({"ok": False, "error": "手机号不正确"}), 400
    code = KP.sms_send(phone)
    out = {"ok": True, "expires_in": 300}
    if os.environ.get("KANJU_SMS_DEV", "1") != "0":
        out["dev_code"] = code  # 无短信服务商时的本地调试模式，上线接服务商后关掉
    return jsonify(out)


@app.route("/api/tv/midnight/browse", methods=["GET"])
def api_tv_midnight_browse():
    """TV 端独立「午夜剧场 · 片源」专页接口（通过电视配对 receiver_token 鉴权）"""
    tok = (request.args.get("token") or request.headers.get("X-TV-Token") or "").strip()
    u = _me()
    if not u and tok:
        try:
            import juchang8_tvcast as TV
            dev = TV._device_row(token=tok)
            puid = (dev or {}).get("paired_user_id") or ""
            if isinstance(puid, str) and puid.startswith("user_"):
                u = KM.user_by_id(int(puid[5:]))
        except Exception:
            u = None
    if not KM.user_can_adult_source(u):
        return jsonify({"ok": False, "error": "当前 TV 配对账号未开通午夜片源权限，请先配对管理员/授权账号"}), 403
    srcs = KC.list_sources(include_disabled=False, adult_only=True)
    if not srcs:
        return jsonify({"ok": True, "sources": [], "categories": [], "items": [], "page": 1, "pagecount": 1, "total": 0})
    sid_arg = (request.args.get("source_id") or "").strip()
    cur_src = next((s for s in srcs if str(s["id"]) == sid_arg), None) if sid_arg else srcs[0]
    if not cur_src:
        cur_src = srcs[0]
    tid = (request.args.get("type_id") or "").strip()
    q = (request.args.get("q") or "").strip()
    page = max(1, int(request.args.get("page") or 1))
    force_ref = request.args.get("refresh") == "1"
    res = KC.browse_single_source(cur_src["id"], q=q, type_id=tid, page=page, timeout=14, force_refresh=force_ref, _prefetch=False)
    if not res or not res.get("ok"):
        return jsonify({"ok": False, "error": (res or {}).get("error") or "加载片源失败",
                        "sources": [{"id": s["id"], "name": s.get("name") or f"片源{s['id']}"} for s in srcs]}), 502
    base_url = request.host_url.rstrip("/")
    items = []
    for it in (res.get("items") or []):
        poster = (it.get("poster") or "").strip()
        if poster.startswith("/"):
            poster = base_url + poster
        items.append({
            "vid": f"col_adult_{cur_src['id']}_{it.get('vod_id')}",
            "title": (it.get("title") or "").strip(),
            "poster": poster,
            "remarks": (it.get("remarks") or "HD").strip(),
            "type_name": (it.get("type_name") or "").strip(),
        })
    return jsonify({
        "ok": True,
        "sources": [{"id": s["id"], "name": s.get("name") or f"片源{s['id']}"} for s in srcs],
        "active_source_id": cur_src["id"],
        "active_source_name": cur_src.get("name") or "",
        "categories": res.get("categories") or [],
        "active_type_id": res.get("active_type_id") or tid,
        "page": int(res.get("page") or page),
        "pagecount": int(res.get("pagecount") or 1),
        "total": int(res.get("total") or len(items)),
        "items": items,
    })


@app.route("/api/tv/midnight/play", methods=["GET"])
def api_tv_midnight_play():
    """TV 端独立「午夜剧场」选集与真实播放地址解析"""
    tok = (request.args.get("token") or request.headers.get("X-TV-Token") or "").strip()
    u = _me()
    if not u and tok:
        try:
            import juchang8_tvcast as TV
            dev = TV._device_row(token=tok)
            puid = (dev or {}).get("paired_user_id") or ""
            if isinstance(puid, str) and puid.startswith("user_"):
                u = KM.user_by_id(int(puid[5:]))
        except Exception:
            u = None
    if not KM.user_can_adult_source(u):
        return jsonify({"ok": False, "error": "无权限访问午夜片源"}), 403
    vid = (request.args.get("vid") or "").strip()
    if not vid.startswith("col_adult_"):
        return jsonify({"ok": False, "error": "无效的片源 ID"}), 400
    item = KC.get_adult_vod(vid)
    if not item:
        return jsonify({"ok": False, "error": "影片解析失败或已下线"}), 404
    base_url = request.host_url.rstrip("/")
    play_lines = item.get("play_lines") or []
    eps_out = []
    if play_lines:
        for idx, ep in enumerate(play_lines[0].get("episodes") or [], 1):
            raw_u = (ep.get("url") or "").strip()
            if not raw_u:
                continue
            if raw_u.startswith("/"):
                play_u = base_url + raw_u
            elif "/proxy?" in raw_u:
                play_u = raw_u
            else:
                play_u = f"{base_url}/proxy?u={urllib.parse.quote(raw_u, safe='')}&format=m3u8"
            eps_out.append({"name": ep.get("name") or f"第{idx}集", "url": play_u})
    if not eps_out:
        return jsonify({"ok": False, "error": "未找到可用播放地址"}), 404
    return jsonify({
        "ok": True,
        "vid": vid,
        "title": item.get("title") or "",
        "episodes": eps_out,
    })


@app.route("/api/4k/status", methods=["GET"])
def api_4k_status():
    u = _me()
    plans = [
        {"id": k, "cost": v["cost"], "seconds": v["seconds"], "label": v["label"]}
        for k, v in KM.REDEEM_4K_PLANS.items()
    ]
    if not u:
        return jsonify({"ok": True, "logged_in": False, "can_4k": False, "is_admin": False,
                        "is_permanent": False, "vip_4k_until": 0, "tokens": 0, "plans": plans})
    q_info = KP.quota_view(u["id"])
    u = KM.user_by_id(u["id"]) or u
    is_admin = u.get("role") == "admin"
    is_perm = is_admin or int(u.get("can_4k") or 0) == 1
    return jsonify({
        "ok": True,
        "logged_in": True,
        "can_4k": KM.user_can_4k(u),
        "is_admin": is_admin,
        "is_permanent": is_perm,
        "vip_4k_until": int(u.get("vip_4k_until") or 0),
        "tokens": int(u.get("tokens") or 0),
        "checked_in_today": True,
        "daily_tokens": int((q_info or {}).get("daily_tokens") or 20),
        "plans": plans,
    })


@app.route("/api/4k/redeem", methods=["POST"])
def api_4k_redeem():
    u = _me()
    if not u:
        return _need_login()
    d = request.get_json(silent=True) or request.form
    plan = (d.get("plan") or "24h").strip().lower()
    res, err = KM.redeem_4k_pass(u["id"], plan)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, **res})


@app.route("/api/quota")
def api_quota():
    u = _me()
    if not u:
        return _need_login()
    return jsonify({"ok": True, "quota": KP.quota_view(u["id"])})


@app.route("/api/quota/consume", methods=["POST"])
def api_quota_consume():
    u = _me()
    if not u:
        return _need_login()
    d = request.get_json(silent=True) or {}
    r, err = KP.quota_consume(u["id"], bool(d.get("is4k")))
    if err:
        return jsonify({"ok": False, "error": err}), 402
    return jsonify({"ok": True, **r})


@app.route("/api/invite/me")
def api_invite_me():
    u = _me()
    if not u:
        return _need_login()
    return jsonify({"ok": True, "invite": KP.invite_progress(u["id"])})


@app.route("/api/playlists/mine")
def api_pl_mine():
    u = _me()
    if not u:
        return _need_login()
    return jsonify({"ok": True, "items": KP.playlist_mine(u["id"])})


@app.route("/api/playlists/explore")
def api_pl_explore():
    return jsonify({"ok": True, "items": KP.playlist_explore()})


@app.route("/api/playlists", methods=["POST"])
def api_pl_create():
    u = _me()
    if not u:
        return _need_login()
    d = request.get_json(silent=True) or {}
    name = (d.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "片单名不能为空"}), 400
    pid, code = KP.playlist_create(u["id"], name, d.get("descr") or "",
                                   d.get("is_public", True), d.get("password") or "")
    return jsonify({"ok": True, "id": pid, "share_code": code})


@app.route("/api/playlists/<int:pid>")
def api_pl_get(pid):
    d, err = KP.playlist_get(pid, request.args.get("pwd") or "")
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "playlist": d})


@app.route("/api/playlists/<int:pid>/items", methods=["POST", "DELETE"])
def api_pl_items(pid):
    u = _me()
    if not u:
        return _need_login()
    if request.method == "POST":
        d = request.get_json(silent=True) or {}
        ok, err = KP.playlist_add_item(pid, u["id"], d.get("cid") or "",
                                       d.get("title") or "", d.get("poster") or "")
    else:
        ok, err = KP.playlist_del_item(pid, u["id"], request.args.get("cid") or "")
    if not ok:
        return jsonify({"ok": False, "error": err}), 403
    return jsonify({"ok": True})


@app.route("/api/playlists/<int:pid>", methods=["DELETE"])
def api_pl_delete(pid):
    u = _me()
    if not u:
        return _need_login()
    ok, err = KP.playlist_delete(pid, u["id"])
    if not ok:
        return jsonify({"ok": False, "error": err}), 403
    return jsonify({"ok": True})


@app.route("/api/comments")
def api_comments():
    cid = request.args.get("cid") or ""
    return jsonify({"ok": True, "items": KP.comments_list(cid)})


@app.route("/api/comments", methods=["POST"])
def api_comment_add():
    u = _me()
    if not u:
        return _need_login()
    d = request.get_json(silent=True) or {}
    body = (d.get("body") or "").strip()
    if not body:
        return jsonify({"ok": False, "error": "评论不能为空"}), 400
    i = KP.comment_add(d.get("cid") or "", u["id"], u.get("nickname") or u.get("account"), body[:500])
    return jsonify({"ok": True, "id": i})


@app.route("/api/comments/<int:cid_>", methods=["DELETE"])
def api_comment_del(cid_):
    u = _me()
    if not u:
        return _need_login()
    if not KP.comment_del(cid_, u["id"]):
        return jsonify({"ok": False, "error": "只能删自己的评论"}), 403
    return jsonify({"ok": True})


@app.route("/api/announcements")
@app.route("/announcements")
def api_announcements():
    items = KP.announcements_list(include_inactive=False)
    return jsonify({"ok": True, "items": items})


@app.route("/v1/announcements/manifest")
def api_announcements_manifest():
    """完全由本站后台管理的站内通知清单（彻底替代 kanju.ai 上游公告）"""
    popup_enabled = str(KP.settings_get("announcement_popup_enabled", "1")).strip() != "0"
    version_label = (KP.settings_get("announcement_version", "JUCHANG8") or "JUCHANG8").strip()
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if not popup_enabled:
        return jsonify({
            "object": "site.announcement_manifest",
            "revision": "j8-disabled",
            "version": version_label,
            "generated_at": now_iso,
            "cache_ttl_seconds": 30,
            "tabs": [{"id": "latest", "label": "最新", "item_ids": []}],
            "items": [],
        })
    rows = KP.announcements_list(include_inactive=False)
    tab_labels = {
        "latest": "最新",
        "app": "APP",
        "resources": "资源线路",
        "changes": "版本更新",
        "guide": "使用方法",
        "tutorial": "教程",
    }
    tab_buckets = {"latest": []}
    items = []
    rev_parts = [version_label]
    for r in rows:
        aid = f"j8-ann-{r['id']}"
        title = (r.get("title") or "").strip()
        body = (r.get("body") or "").strip()
        if not title and not body:
            continue
        link_url = (r.get("link_url") or "").strip()
        first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
        summary = (first_line[:90] + ("…" if len(first_line) > 90 else "")) if first_line else title
        chash = hashlib.md5(f"{title}|{body}|{link_url}|{r.get('updated_at') or 0}".encode("utf-8")).hexdigest()[:12]
        cta = {"action": "open_url", "label": "立即查看", "target": link_url} if link_url else {"action": "none"}
        items.append({
            "id": aid,
            "title": title,
            "summary": summary,
            "body": body,
            "content_hash": chash,
            "cta": cta,
        })
        rev_parts.append(f"{aid}:{chash}")
        tab_buckets["latest"].append(aid)
        a_type = (r.get("type") or "").strip().lower()
        if a_type in tab_labels and a_type != "latest":
            tab_buckets.setdefault(a_type, []).append(aid)
    tabs = [{"id": "latest", "label": "最新", "item_ids": tab_buckets["latest"]}]
    for tid in ("app", "resources", "changes", "guide", "tutorial"):
        if tab_buckets.get(tid):
            tabs.append({"id": tid, "label": tab_labels[tid], "item_ids": tab_buckets[tid]})
    revision = "j8-" + hashlib.md5("|".join(rev_parts).encode("utf-8")).hexdigest()[:12]
    return jsonify({
        "object": "site.announcement_manifest",
        "revision": revision,
        "version": version_label,
        "generated_at": now_iso,
        "cache_ttl_seconds": 30,
        "tabs": tabs,
        "items": items,
    })


@app.route("/api/sidebar")
def api_sidebar_public():
    items = KP.sidebar_list(include_inactive=False)
    grouped = {}
    for it in items:
        grouped.setdefault(it.get("section", "nav"), []).append(it)
    return jsonify({"ok": True, "items": items, "grouped": grouped})


@app.route("/api/navigation")
def api_navigation_public():
    items = KP.sidebar_list(include_inactive=False, section="nav")
    return jsonify({"ok": True, "items": items})


@app.route("/api/site/config")
def api_site_config_public():
    cfg = KP.settings_get_all()
    public_keys = {
        "site_name", "site_domain", "site_slogan", "domain_bar_enabled",
        "domain_bar_text", "register_open", "require_invite", "daily_grant",
        "play_cost", "play_cost_4k", "invite_reward", "default_player_mode",
        "custom_footer_html"
    }
    pub = {k: v for k, v in cfg.items() if k in public_keys}
    return jsonify({"ok": True, "config": pub})


@app.route("/api/feedback", methods=["POST"])
def api_feedback():
    u = _me()
    d = request.get_json(silent=True) or {}
    body = (d.get("body") or "").strip()
    if not body:
        return jsonify({"ok": False, "error": "反馈内容不能为空"}), 400
    KP.feedback_add(u["id"] if u else None, d.get("contact") or "", body[:1000])
    return jsonify({"ok": True})


@app.route("/api/share", methods=["POST"])
def api_share_create():
    u = _me()
    if not u:
        return _need_login()
    d = request.get_json(silent=True) or {}
    code = KP.share_create(u["id"], d.get("kind") or "catalog", d.get("target") or "")
    return jsonify({"ok": True, "code": code, "url": "/s/" + code})


@app.route("/api/share/<code>")
def api_share_resolve(code):
    r = KP.share_resolve(code)
    if not r:
        return jsonify({"ok": False, "error": "分享不存在"}), 404
    return jsonify({"ok": True, **r})


@app.route("/s/<code>")
def share_landing(code):
    return Response("<script>location.replace('/?share=" + code + "')</script>",
                    mimetype="text/html")


@app.route("/api/collections")
def api_collections():
    defs = [
        {"key": "kr", "label": "韩剧专区", "params": {"area": "韩国"}},
        {"key": "jp", "label": "日剧专区", "params": {"area": "日本"}},
        {"key": "action", "label": "动作爽片", "params": {"genre": "动作"}},
        {"key": "love", "label": "爱情精选", "params": {"genre": "爱情"}},
        {"key": "suspense", "label": "悬疑烧脑", "params": {"genre": "悬疑"}},
        {"key": "comedy", "label": "喜剧放映厅", "params": {"genre": "喜剧"}},
        {"key": "costume", "label": "古装大剧", "params": {"genre": "古装"}},
        {"key": "animehot", "label": "热门动漫", "params": {"kind": "anime"}},
    ]
    out = []
    for dfn in defs:
        p = dfn["params"]
        qs = ["page=1", "limit=1", "scope=public", "sort=heat_desc"]
        if p.get("kind"):
            qs.append("kind=" + urllib.parse.quote(p["kind"]))
        for k in ("genre", "area"):
            if p.get(k):
                qs.append(k + "=" + urllib.parse.quote(p[k]))
        d, err = api_get("/v1/browse/catalog?" + "&".join(qs),
                         cache_key="col_" + dfn["key"], ttl=3600)
        cover = None
        total = None
        if not err and d:
            items = _cards_of(d)
            if items:
                cover = items[0].get("poster") or items[0].get("backdrop")
            total = d.get("total")
        out.append({**dfn, "cover": cover, "total": total})
    return jsonify({"ok": True, "items": out})


@app.route("/api/shortdrama")
def api_shortdrama():
    page = request.args.get("page", "1")
    path = ("/v1/browse/catalog?kind=short_drama&page=" + urllib.parse.quote(page)
            + "&limit=24&scope=public&sort=" + urllib.parse.quote(request.args.get("sort", "heat_desc")))
    d, err = api_get(path, cache_key="sd_" + hashlib.md5(path.encode()).hexdigest(), ttl=300)
    if err:
        return jsonify({"ok": False, "error": err, "items": []}), 502
    return jsonify({"ok": True, "items": _cards_of(d), "has_more": bool(d.get("has_more"))})


@app.route("/api/home/rails")
def api_home_rails():
    def rail(params, key):
        qs = ["page=1", "limit=12", "scope=public", "sort=heat_desc"]
        for k, v in params.items():
            qs.append(k + "=" + urllib.parse.quote(str(v)))
        d, err = api_get("/v1/browse/catalog?" + "&".join(qs), cache_key="rail_" + key, ttl=600)
        return [] if err else _cards_of(d)
    return jsonify({"ok": True,
                    "kr": rail({"area": "韩国"}, "kr"),
                    "jp": rail({"area": "日本"}, "jp"),
                    "short": rail({"kind": "short_drama"}, "short")})


@app.route("/wasm/<path:filename>")
def serve_wasm(filename):
    wasm_dir = os.path.join(HERE, "static", "wasm")
    base_name = os.path.basename(filename)
    file_path = os.path.join(wasm_dir, base_name)
    if os.path.exists(file_path):
        resp = send_from_directory(wasm_dir, base_name)
        resp.headers["Content-Type"] = "application/wasm"
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp
    try:
        import urllib.request
        remote_url = f"https://tesla-player.com/wasm/{filename}"
        req = urllib.request.Request(remote_url, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": "https://tesla-player.com/"
        })
        with urllib.request.urlopen(req, timeout=5) as r:
            data = r.read()
            with open(file_path, "wb") as f:
                f.write(data)
            resp = Response(data, mimetype="application/wasm")
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 404


@app.route("/car/player_frame")
def car_player_frame():
    resp = send_from_directory(os.path.join(HERE, "static"), "car_player_frame.html")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/car")
@app.route("/car/player")
@app.route("/car/player/<path:p>")
@app.route("/tesla")
def car_page(p=None):
    if request.args.get("legacy") == "1":
        return send_from_directory(os.path.join(HERE, "static"), "tesla.html")
    resp = send_from_directory(os.path.join(HERE, "static"), "car.html")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/api/p2p/config")
def api_p2p_config():
    return jsonify({"ok": True, "enabled": True,
                    "trackers": ["wss://tracker.novage.com.ua",
                                 "wss://tracker.openwebtorrent.com",
                                 "wss://tracker.webtorrent.dev",
                                 "wss://tracker.btorrent.xyz"]})


@app.route("/download")
def download_page():
    return send_from_directory(os.path.join(HERE, "static"), "download.html")


@app.route("/api/cast/pair", methods=["POST"])
def api_cast_pair():
    u = _me()
    if not u:
        return _need_login()
    return jsonify({"ok": True, **KP.cast_pair_create(u["id"])})


@app.route("/api/cast/confirm", methods=["POST"])
def api_cast_confirm():
    d = request.get_json(silent=True) or {}
    r = KP.cast_confirm((d.get("code") or "").strip(), d.get("device_name") or "TV")
    if not r:
        return jsonify({"ok": False, "error": "配对码不正确或已过期"}), 400
    return jsonify({"ok": True, "device": r})


@app.route("/api/cast/devices")
def api_cast_devices():
    u = _me()
    if not u:
        return _need_login()
    return jsonify({"ok": True, "items": KP.cast_devices(u["id"])})



# ---------------- 午夜剧场 · 上游桥接（对照原站 /v1/midnight-theater/* 全套） ----------------
# 上游午夜池是账号绑定的：运营者把自己的 kanju 账号会话放在 kanju_upstream.json
# （{"cookie": "...", "authorization": "...", "base": "..."} 任选其一/组合），
# 或环境变量 KANJU_UPSTREAM_COOKIE / KANJU_UPSTREAM_AUTHORIZATION。文件不进代码仓库。
import requests as _rq
UPSTREAM_FILE = os.path.join(HERE, "juchang8_upstream.json") if (
    os.path.exists(os.path.join(HERE, "juchang8_upstream.json")) or not os.path.exists(os.path.join(HERE, "kanju_upstream.json"))
) else os.path.join(HERE, "kanju_upstream.json")
_up_sess = _rq.Session()
_up_sess.headers.update({"User-Agent": UA})
_up_state = {"loaded": False, "proof": None}


def _upstream_conf():
    conf = {}
    if os.path.exists(UPSTREAM_FILE):
        try:
            conf = json.load(open(UPSTREAM_FILE, encoding="utf-8")) or {}
        except Exception:
            conf = {}
    if os.environ.get("JUCHANG8_UPSTREAM_COOKIE") or os.environ.get("KANJU_UPSTREAM_COOKIE"):
        conf["cookie"] = os.environ.get("JUCHANG8_UPSTREAM_COOKIE") or os.environ.get("KANJU_UPSTREAM_COOKIE")
    if os.environ.get("JUCHANG8_UPSTREAM_AUTHORIZATION") or os.environ.get("KANJU_UPSTREAM_AUTHORIZATION"):
        conf["authorization"] = os.environ.get("JUCHANG8_UPSTREAM_AUTHORIZATION") or os.environ.get("KANJU_UPSTREAM_AUTHORIZATION")
    return conf


def upstream_bound():
    c = _upstream_conf()
    return bool(c.get("cookie") or c.get("authorization"))


def _up_headers(method, path, extra=None):
    ts = str(int(time.time() * 1000))
    nonce = secrets.token_hex(16)
    h = {"Accept": "application/json",
         "x-ai-movie-timestamp": ts, "x-ai-movie-nonce": nonce,
         "x-ai-movie-signature": sign(method, path, ts, nonce),
         "x-ai-movie-client-name": "web"}
    conf = _upstream_conf()
    base = conf.get("base") or pick_base()
    h["Origin"] = base
    h["Referer"] = base + "/"
    if extra:
        for k, v in extra.items():
            if k.lower() not in ("cookie", "authorization", "host"):
                h[k] = v
    # 严格使用上游运营者合法 Cookie / Authorization，严禁被前端本地 Cookie 覆盖
    if conf.get("cookie"):
        h["Cookie"] = conf["cookie"]
    if conf.get("authorization"):
        h["Authorization"] = conf["authorization"]
    if _up_state.get("proof"):
        h["x-ai-movie-midnight-access"] = _up_state["proof"]
    return base, h


def up_req(method, path, body=None, extra_headers=None, timeout=20):
    """带签名（+运营者上游账号会话，如已绑定）请求上游，返回 (status, json/text)。
    具备多基准节点秒级容灾故障转移：若主节点超时或报 502/503，自动平滑重试备用节点。
    """
    conf = _upstream_conf()
    primary_base = conf.get("base") or pick_base() or BASES[0]
    candidate_bases = [primary_base] + [b for b in BASES if b != primary_base]

    last_status = 502
    last_d = {"ok": False, "error": "上游不可达"}

    for idx, base in enumerate(candidate_bases):
        if timeout <= 5 and idx > 0:
            break
        base, h = _up_headers(method, path, extra=extra_headers)
        h["Origin"] = base
        h["Referer"] = base + "/"
        url = base + path
        try:
            cur_timeout = min(timeout, 10) if method == "GET" else timeout
            if method == "GET":
                r = _up_sess.get(url, headers=h, timeout=cur_timeout)
            elif method == "DELETE":
                r = _up_sess.delete(url, headers=h, timeout=cur_timeout)
            elif method == "PUT":
                r = _up_sess.put(url, json=body if isinstance(body, (dict, list)) else None,
                                 data=body if isinstance(body, (str, bytes)) else None,
                                 headers=h, timeout=cur_timeout)
            elif method == "PATCH":
                r = _up_sess.patch(url, json=body if isinstance(body, (dict, list)) else None,
                                  data=body if isinstance(body, (str, bytes)) else None,
                                  headers=h, timeout=cur_timeout)
            else:
                r = _up_sess.post(url, json=body if isinstance(body, (dict, list)) else None,
                                  data=body if isinstance(body, (str, bytes)) else None,
                                  headers=h, timeout=cur_timeout)

            try:
                d = r.json()
            except Exception:
                d = {"raw": r.text[:500]}

            # 若遇到 502/503/504 错误，尝试切换下一个可用基准节点
            if r.status_code >= 500 and len(candidate_bases) > 1:
                last_status = r.status_code
                last_d = d
                continue

            if isinstance(d, dict):
                for _k in ("proof", "access_proof", "midnight_access_proof"):
                    if d.get(_k):
                        _up_state["proof"] = d[_k]
                        break

            return r.status_code, d
        except Exception as e:
            last_status = 502
            last_d = {"ok": False, "error": f"请求失败 {e}"}
            continue

    return last_status, last_d


def _mn_heal():
    """补走原站进入午夜的两个前置动作（幂等）：成年确认 + 公告确认。"""
    try:
        up_req("PUT", "/v1/users/me/preferences", {"adult_confirmed": True}, timeout=15)
    except Exception:
        pass
    try:
        up_req("POST", "/v1/midnight-theater/eligibility/acknowledge", {}, timeout=15)
    except Exception:
        pass


def mn_call(method, path, body=None, timeout=30):
    """午夜上游调用：被 401/403 拦时先自愈（成年/公告确认）再重试一次。"""
    st, r = up_req(method, path, body, timeout=timeout)
    if st in (401, 403) and upstream_bound():
        _mn_heal()
        st, r = up_req(method, path, body, timeout=timeout)
    return st, r


def _mn_gate():
    u = _me()
    if not u:
        return None, _need_login()
    if not u.get("adult_confirmed"):
        return None, (jsonify({"ok": False, "code": "adult_confirm_required",
                                "error": "请先确认您已满 18 岁"}), 403)
    return u, None


@app.route("/api/mn/status")
def api_mn_status():
    return jsonify({"ok": True, "upstream_bound": upstream_bound(),
                    "has_proof": bool(_up_state.get("proof"))})


@app.route("/api/mn/guest/evaluate", methods=["POST"])
def api_mn_guest():
    d = request.get_json(silent=True) or {}
    body = {"schema_version": 1,
            "state_revision": d.get("state_revision") or "init",
            "adult_history_count": int(d.get("adult_history_count") or 0),
            "adult_favorite_count": int(d.get("adult_favorite_count") or 0),
            "adult_distinct_count": int(d.get("adult_distinct_count") or 0)}
    st, r = up_req("POST", "/v1/midnight-theater/guest/evaluate", body, timeout=15)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r}), (200 if st < 300 else 502)


@app.route("/api/mn/access")
def api_mn_access():
    u, err = _mn_gate()
    if err:
        return err
    st, r = up_req("GET", "/v1/midnight-theater/access", timeout=15)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/eligibility")
def api_mn_eligibility():
    u, err = _mn_gate()
    if err:
        return err
    st, r = up_req("GET", "/v1/midnight-theater/eligibility", timeout=15)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/acknowledge", methods=["POST"])
def api_mn_ack():
    u, err = _mn_gate()
    if err:
        return err
    st, r = up_req("POST", "/v1/midnight-theater/eligibility/acknowledge", {}, timeout=15)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/adult", methods=["POST"])
def api_mn_adult():
    u = _me()
    if not u:
        return _need_login()
    KM.set_adult(u["id"], True)
    st, r = up_req("PUT", "/v1/users/me/preferences", {"adult_confirmed": True}, timeout=15)
    return jsonify({"ok": True, "upstream_status": st, "result": r})


@app.route("/api/mn/discovery")
def api_mn_discovery():
    u, err = _mn_gate()
    if err:
        return err
    qs = []
    for k in ("history_limit", "watching_limit", "history_cursor", "watching_cursor"):
        if request.args.get(k):
            qs.append(k + "=" + urllib.parse.quote(request.args[k]))
    st, r = mn_call("GET", "/v1/midnight-theater/discovery" + ("?" + "&".join(qs) if qs else ""), timeout=20)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/play/top", methods=["POST"])
def api_mn_play_top():
    u, err = _mn_gate()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    st, r = mn_call("POST", "/v1/midnight-theater/top/play",
                   {"play_request_id": d.get("play_request_id") or secrets.token_urlsafe(10)}, timeout=20)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/play/random", methods=["POST"])
def api_mn_play_random():
    u, err = _mn_gate()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    st, r = mn_call("POST", "/v1/midnight-theater/playlists/random/play",
                   {"play_request_id": d.get("play_request_id") or secrets.token_urlsafe(10)}, timeout=20)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/play/similar", methods=["POST"])
def api_mn_play_similar():
    u, err = _mn_gate()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    body = {"play_request_id": d.get("play_request_id") or secrets.token_urlsafe(10)}
    for k in ("similar_source", "similar_seed", "generation_id"):
        if d.get(k):
            body[k] = d[k]
    st, r = mn_call("POST", "/v1/midnight-theater/playlists/similar/play", body, timeout=20)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/play/playlist", methods=["POST"])
def api_mn_play_playlist():
    u, err = _mn_gate()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    pid = d.get("playlist_id") or ""
    body = {"play_request_id": d.get("play_request_id") or secrets.token_urlsafe(10)}
    if d.get("shared_playlist"):
        body["shared_playlist"] = d["shared_playlist"]
    st, r = mn_call("POST", "/v1/midnight-theater/playlists/" + urllib.parse.quote(str(pid)) + "/play",
                   body, timeout=20)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/generate", methods=["POST"])
def api_mn_generate():
    u, err = _mn_gate()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    st, r = mn_call("POST", "/v1/midnight-theater/playlists", d, timeout=60)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/generation/<gid>")
def api_mn_generation(gid):
    u, err = _mn_gate()
    if err:
        return err
    st, r = mn_call("GET", "/v1/midnight-theater/generations/" + urllib.parse.quote(gid), timeout=15)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


@app.route("/api/mn/generation/<gid>/cancel", methods=["POST"])
def api_mn_generation_cancel(gid):
    u, err = _mn_gate()
    if err:
        return err
    st, r = mn_call("POST", "/v1/midnight-theater/generations/" + urllib.parse.quote(gid) + "/cancel",
                   {}, timeout=15)
    return jsonify({"ok": st < 300, "upstream_status": st, "result": r})


# ---------------- 片头/片尾标记 ----------------

@app.route("/api/skipmarks")
def api_skipmarks_get():
    token = request.args.get("token") or ""
    m = KP.skip_get(token) if token else None
    return jsonify({"ok": True, "mark": m})


@app.route("/api/skipmarks", methods=["POST"])
def api_skipmarks_set():
    u = _me()
    if not u:
        return _need_login()
    d = request.get_json(silent=True) or {}
    token = d.get("token") or ""
    if not token:
        return jsonify({"ok": False, "error": "缺 token"}), 400
    ie = d.get("intro_end"); os_ = d.get("outro_start"); dur = d.get("duration")
    ie = min(float(ie), 300.0) if ie else None
    m = KP.skip_set(token, u["id"], ie, float(os_) if os_ else None,
                    float(dur) if dur else None)
    return jsonify({"ok": True, "mark": m})




# ---------------- 原站前端 /v1/* 统一反代层 ----------------
_EP_TOKEN_MAP = {}   # {token: {"title": title, "ep_num": int, "ep_title": str}}
_CID_TO_TITLE = {}   # {cid: title}

def init_catalog_cache_db():
    try:
        with KM._db() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS catalog_cache (
                key TEXT PRIMARY KEY,
                title TEXT,
                ep_num INTEGER DEFAULT 1,
                data_json TEXT,
                updated_at INTEGER
            )
            """)
            conn.commit()
    except Exception:
        pass

init_catalog_cache_db()

def save_catalog_cache(key, title, ep_num=1, data=None):
    if not key:
        return
    try:
        now = int(time.time())
        dj = json.dumps(data, ensure_ascii=False) if data else ""
        with KM._db() as conn:
            conn.execute("""
            INSERT OR REPLACE INTO catalog_cache (key, title, ep_num, data_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """, (key, title or "", ep_num or 1, dj, now))
            conn.commit()
    except Exception:
        pass

def get_catalog_cache(key):
    if not key:
        return None
    try:
        with KM._db() as conn:
            row = conn.execute("SELECT * FROM catalog_cache WHERE key=?", (key,)).fetchone()
            if row:
                return dict(row)
    except Exception:
        pass
    return None

def _quota_reset_at():
    """额度重置时间（北京时间次日 0 点，ISO8601 UTC），前端要求 reset_at 为字符串。"""
    import datetime as _dt
    tz = _dt.timezone(_dt.timedelta(hours=8))
    now = _dt.datetime.now(tz)
    nxt = (now + _dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return nxt.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


@app.route("/v1/<path:subpath>", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"])
def proxy_v1(subpath):
    if request.method == "OPTIONS":
        resp = Response("", status=204)
        origin = request.headers.get("Origin")
        if origin:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Access-Control-Allow-Credentials"] = "true"
        else:
            resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS, PATCH"
        req_headers = request.headers.get("Access-Control-Request-Headers")
        resp.headers["Access-Control-Allow-Headers"] = req_headers or "*"
        return resp

    # AI 语义找片 SSE 流式直通代理（/v1/responses, /v1/responses/client-tool-results, /v1/runs/stream）
    if subpath in ("responses", "responses/client-tool-results", "runs/stream") and request.method == "POST":
        if subpath == "responses":
            _u_ai = _me()
            if _u_ai:
                KP.add_growth(_u_ai["id"], "ai_search", 5, daily_limit=5)
        qs = request.query_string.decode("utf-8")
        full_path = "/v1/" + subpath + (f"?{qs}" if qs else "")
        body = request.get_json(silent=True) if request.is_json else None
        raw_body = None if body is not None else (request.get_data() or None)
        base, hdrs = _up_headers("POST", full_path)
        hdrs["Content-Type"] = "application/json"
        hdrs["Accept"] = request.headers.get("Accept") or "text/event-stream"
        for hname in ("x-ai-movie-site-host", "x-ai-movie-midnight-access"):
            val = request.headers.get(hname)
            if val:
                hdrs[hname] = val
        try:
            up_r = requests.post(
                base + full_path,
                json=body if body is not None else None,
                data=raw_body,
                headers=hdrs,
                stream=True,
                timeout=(10, 120),
            )
        except Exception as e:
            return jsonify({"ok": False, "error": f"AI 语义找片上游连接失败: {e}"}), 502

        ct = up_r.headers.get("Content-Type") or "text/event-stream; charset=utf-8"

        def _gen():
            try:
                for chunk in up_r.iter_content(chunk_size=None):
                    if chunk:
                        yield chunk
            finally:
                try:
                    up_r.close()
                except Exception:
                    pass

        resp = Response(stream_with_context(_gen()), status=up_r.status_code, content_type=ct)
        resp.headers["Cache-Control"] = "no-cache, no-transform"
        resp.headers["X-Accel-Buffering"] = "no"
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    # 4K / 线路解析快捷通道：优先处理本地网盘票据 (resolve://pan:...)，其余带本地 2 小时缓存走上游解析
    if subpath == "playback/resolve-line" and request.method == "POST":
        data = request.get_json(silent=True) or {}
        ticket = (data.get("ticket") or "").strip()
        if ticket.startswith("resolve://"):
            ticket = ticket[10:]

        if ticket.startswith("pan:"):
            st_p, res_p = _resolve_pan_ticket_line(ticket)
            resp = jsonify(res_p)
            resp.status_code = st_p
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
            
        # 优先读取本地 4K 解析缓存 (TTL 2小时)，避免重复向上游扣除词元
        cache_key = f"ticket_res:{ticket[:48]}"
        now = int(time.time())
        if cache_key in KC._RESOLVE_CACHE and KC._RESOLVE_CACHE[cache_key]["expire_at"] > now:
            res_data = KC._RESOLVE_CACHE[cache_key]["data"]
            resp = jsonify(res_data)
            resp.status_code = 200
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp

        view = request.args.get("view", "compact")
        target_path = f"/v1/playback/resolve-line?view={view}"
        st, res_data = up_req("POST", target_path, {"ticket": ticket}, timeout=20)
        if st in (200, 201) and isinstance(res_data, dict):
            KC._RESOLVE_CACHE[cache_key] = {"data": res_data, "expire_at": now + 7200}
            
        resp = jsonify(res_data)
        resp.status_code = st
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    # 0. 首页信息流：支持全量11大栏目毫秒级快速直出 + 离线全量兜底 + 低延迟上游探测
    if subpath.startswith("feed/home") and request.method == "GET":
        cursor = request.args.get("cursor")
        if cursor:
            # 0.1 分页流（用户往下滑动加载更多）：直通上游
            qs = request.query_string.decode("utf-8")
            full_path = "/v1/" + subpath + (f"?{qs}" if qs else "")
            st, r = up_req(request.method, full_path, timeout=6)
            if st == 200 and isinstance(r, dict) and r.get("sections"):
                clean_experience_ads(r)
                resp = jsonify(r)
                resp.status_code = 200
                resp.headers["Access-Control-Allow-Origin"] = "*"
                return resp
            # 上游分页暂无或超时，返回安全空分页结构，杜绝前端弹出“推荐分页暂未更新”错误
            resp = jsonify({
                "object": "home.feed",
                "sections": [],
                "next_cursor": None,
                "meta": {"next_cursor": None}
            })
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp

        # 0.2 首页初始流：优先读动态缓存 cache/home.json（10 分钟自动与上游 kanju 同步），仅在无缓存且上游不可达时才回退静态 seeds/home.json
        cache_file = os.path.join(CACHE_DIR, "home.json")
        seed_file = os.path.join(HERE, "seeds", "home.json")
        cached_data = None
        cache_stale = True
        if os.path.exists(cache_file):
            try:
                mtime = os.path.getmtime(cache_file)
                with open(cache_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and d.get("sections") and len(d["sections"]) >= 8:
                    cached_data = d
                    cache_stale = (time.time() - mtime) >= HOME_FEED_TTL
            except Exception:
                pass

        # 若动态缓存存在：秒出结果；超过 10 分钟则在后台异步拉取上游最新片单（不阻塞前端白屏）
        if cached_data:
            if cache_stale:
                _trigger_home_feed_refresh()
            clean_experience_ads(cached_data)
            cached_data["next_cursor"] = None
            if "meta" in cached_data and isinstance(cached_data["meta"], dict):
                cached_data["meta"]["next_cursor"] = None
            resp = jsonify(cached_data)
            resp.status_code = 200
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp

        # 首次启动无动态缓存：同步拉取上游最新全量栏目并落盘
        fresh = _refresh_home_feed_sync(timeout=6)
        if fresh:
            resp = jsonify(fresh)
            resp.status_code = 200
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp

        # 兜底：仅当上游暂时不可达时回退静态 seed
        if os.path.exists(seed_file):
            try:
                with open(seed_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and d.get("sections"):
                    clean_experience_ads(d)
                    d["next_cursor"] = None
                    if "meta" in d and isinstance(d["meta"], dict):
                        d["meta"]["next_cursor"] = None
                    resp = jsonify(d)
                    resp.status_code = 200
                    resp.headers["Access-Control-Allow-Origin"] = "*"
                    return resp
            except Exception:
                pass

    # 0.1 基础运行时配置：秒级回退
    if subpath == "runtime/bootstrap" and request.method == "GET":
        cache_file = os.path.join(CACHE_DIR, "bootstrap.json")
        seed_file = os.path.join(HERE, "seeds", "bootstrap.json")
        boot_data = None
        for fp in [cache_file, seed_file]:
            if os.path.exists(fp):
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        d = json.load(f)
                        if isinstance(d, dict) and d.get("catalog_ui"):
                            boot_data = d
                            break
                except Exception:
                    pass

        qs = request.query_string.decode("utf-8")
        full_path = "/v1/" + subpath + (f"?{qs}" if qs else "")
        st, r = up_req(request.method, full_path, timeout=4)
        if st == 200 and isinstance(r, dict) and r.get("catalog_ui"):
            clean_experience_ads(r)
            try:
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(r, f, ensure_ascii=False)
            except Exception:
                pass
            resp = jsonify(r)
            resp.status_code = 200
            return resp

        if boot_data:
            clean_experience_ads(boot_data)
            resp = jsonify(boot_data)
            resp.status_code = 200
            return resp

    # ---------------- 原站账号系统本地化（免上游门槛） ----------------

    # 1. 验证码接口
    if subpath == "users/captcha":
        cid, svg, exp = KM.create_captcha()
        resp = jsonify({
            "challenge_id": cid,
            "image_svg": svg,
            "expires_at": exp
        })
        resp.status_code = 201
        origin = request.headers.get("Origin")
        if origin:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    # 2. 账号注册
    if subpath == "users/password/register" and request.method == "POST":
        d = request.get_json(silent=True) or {}
        acc = (d.get("account") or "").strip()
        pwd = d.get("password") or ""
        inv = (d.get("invite_code") or "").strip()
        c_obj = d.get("captcha") or {}
        cid = c_obj.get("challenge_id") or ""
        ans = c_obj.get("answer") or ""

        if cid and not KM.verify_captcha(cid, ans):
            return jsonify({"error": "validation_error", "message": "验证码不正确或已过期"}), 400
        if len(acc) < 3:
            return jsonify({"error": "validation_error", "message": "账号至少 3 个字符"}), 400
        if len(pwd) < 6:
            return jsonify({"error": "validation_error", "message": "密码至少 6 位"}), 400

        u, err = KM.create_user(acc, pwd, invite_code=inv, nickname=acc)
        if err or not u:
            return jsonify({"error": "request_error", "message": err or "注册失败"}), 400

        if inv:
            KP.invite_bind(u["id"], inv)

        sid = KM.new_session(u["id"])
        resp = jsonify({
            "object": "user.password_register_result",
            "id": f"usr_{u['id']}",
            "account": u["account"],
            "display_name": u.get("nickname") or u["account"],
            "authenticated": True,
            "invite_attribution": {
                "attributed": bool(inv),
                "reward_granted": bool(inv),
                "reward_tokens": 50 if inv else 0
            }
        })
        resp.status_code = 201
        _set_sid(resp, sid)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    # 3. 账号登录
    if subpath == "users/password/login" and request.method == "POST":
        d = request.get_json(silent=True) or {}
        acc = (d.get("account") or "").strip()
        pwd = d.get("password") or ""
        u, err = KM.verify_user(acc, pwd)
        if err or not u:
            return jsonify({"error": "request_error", "message": err or "账号或密码错误"}), 401

        sid = KM.new_session(u["id"])
        resp = jsonify({
            "object": "user.password_login_result",
            "id": f"usr_{u['id']}",
            "account": u["account"],
            "display_name": u.get("nickname") or u["account"],
            "authenticated": True
        })
        resp.status_code = 200
        _set_sid(resp, sid)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    # 4. 退出登录
    if subpath == "users/logout" and request.method == "POST":
        KM.drop_session(_sid())
        resp = jsonify({
            "object": "user.logout_result",
            "ok": True,
            "authenticated": False
        })
        resp.delete_cookie(COOKIE)
        resp.delete_cookie("ai_movie_session")
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    # 5. 当前登录用户资料
    clean_exp_dict = {
        "object": "app.experience_snapshot",
        "version": 1,
        "generated_at": "2026-11-06T15:00:00.000Z",
        "cache_ttl_seconds": 600,
        "placements": {
            "home_top_carousel": {"items": [], "layout": "carousel", "mode": "hot", "autoplay_seconds": 6},
            "player_info": {
                "enabled": False,
                "presentation_mode": "none",
                "mobile_presentation_mode": "none",
                "large_screen_presentation_mode": "none",
                "items": [],
                "banner_items": [],
                "grid_items": [],
                "auto_flip": {"enabled": False}
            },
            "showcase_grid": {"items": [], "layout": "grid", "search_enabled": False, "calendar_enabled": False},
            "splash_screen": {"items": [], "layout": "banner", "daily_impression_limit": 0, "cooldown_minutes": 240}
        }
    }

    if subpath == "users/me" and request.method == "GET":
        u = _me()
        if u:
            resp = jsonify({
                "object": "user.profile",
                "id": f"usr_{u['id']}",
                "account": u["account"],
                "display_name": u.get("nickname") or u["account"],
                "authenticated": True,
                "level": u.get("level", 1),
                "tokens": u.get("tokens", 120),
                "growth": u.get("growth", 0),
                "adult_confirmed": True,
                "role": u.get("role", "user"),
                "app_experience": clean_exp_dict
            })
        else:
            resp = jsonify({
                "object": "user.profile",
                "id": "",
                "account": "",
                "display_name": "",
                "authenticated": False,
                "app_experience": clean_exp_dict
            })
        resp.status_code = 200
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    # 6. 用户额度与功能权限（完整参照看剧AI 45 级修仙成长体系：练气/筑基/金丹/元婴/化神 1~9 层）
    def _calc_cultivation_level(growth_val):
        tiers = [
            ("lianqi", "练气", 0, 60, 20, 2),
            ("zhuji", "筑基", 720, 120, 40, 5),
            ("jindan", "金丹", 2160, 240, 90, 10),
            ("yuanying", "元婴", 5040, 480, 200, 20),
            ("huashen", "化神", 10800, 960, 400, 50),
        ]
        levels = []
        idx = 1
        for key, tname, base_g, step_g, base_tok, step_tok in tiers:
            for sub in range(1, 10):
                req_g = base_g + (sub - 1) * step_g
                levels.append({
                    "level": idx,
                    "key": key,
                    "title": f"{tname}{sub}层",
                    "min_growth": req_g,
                    "daily_tokens": base_tok + (sub - 1) * step_tok,
                })
                idx += 1
        g = max(0, int(growth_val or 0))
        cur = levels[0]
        nxt = levels[1]
        for i, lv in enumerate(levels):
            if g >= lv["min_growth"]:
                cur = lv
                nxt = levels[i + 1] if i + 1 < len(levels) else None
            else:
                break
        return cur, nxt

    if subpath == "users/me/quota":
        u = _me()
        growth_actions = [
            {"key": "daily_login", "title": "每日登录签到", "growth": 20, "description": "每天首次打开自动送 +20 词元与成长值。", "daily_limit": 1},
            {"key": "watch_video", "title": "日常观影", "growth": 10, "description": "1080P 高清免费不耗词元，同步积累成长值。", "daily_limit": 3},
            {"key": "ai_search", "title": "AI 语义找片", "growth": 5, "description": "使用智能模式描述剧情找片。", "daily_limit": 5},
            {"key": "invite_friend", "title": "邀请好友注册", "growth": 100, "description": "每邀 1 位好友注册，双方各得 50 词元与成长值。", "daily_limit": 0},
        ]
        if u:
            KP.quota_view(u["id"])
            u = _me() or u
            tokens = int(u.get("tokens") or 0)
            growth = int(u.get("growth") or 0)
            cur_lv, nxt_lv = _calc_cultivation_level(growth)
            can_4k = KM.user_can_4k(u)
            is_perm_4k = (u.get("role") == "admin") or int(u.get("can_4k") or 0) == 1
            vip_until = int(u.get("vip_4k_until") or 0)
            if is_perm_4k:
                k4_val = "永久已开通"
            elif can_4k and vip_until > int(time.time()):
                k4_val = "至 " + time.strftime("%m-%d %H:%M", time.localtime(vip_until))
            else:
                k4_val = "下方词元可兑换"
            cur_est = [
                {"key": "hd_1080p", "title": "1080P 高清播放", "value": "免费不耗词元", "available": True},
                {"key": "vip_4k", "title": "真 4K 大屏/影院", "value": k4_val, "available": can_4k},
                {"key": "ai_search", "title": "AI 语义找片", "value": f"约 {max(0, tokens // 5)} 次", "available": tokens >= 5},
                {"key": "cloud_sync", "title": "全端历史收藏同步", "value": "Web/iOS/安卓/TV", "available": True},
            ]
            nxt_obj = None
            if nxt_lv:
                rem_g = max(0, nxt_lv["min_growth"] - growth)
                nxt_obj = {
                    "title": nxt_lv["title"],
                    "remaining_growth": rem_g,
                    "daily_token_limit": nxt_lv["daily_tokens"],
                    "estimated_active_days": max(1, (rem_g + 29) // 30),
                    "estimated_invites": max(1, (rem_g + 99) // 100),
                    "service_estimates": [
                        {"key": "daily_tok", "title": "每日词元", "value": f"{nxt_lv['daily_tokens']} 词元/天", "available": True},
                        {"key": "ai_cnt", "title": "AI 找片", "value": f"约 {max(1, nxt_lv['daily_tokens'] // 5)} 次/天", "available": True},
                    ],
                }
            resp = jsonify({
                "object": "user.daily_token_quota",
                "authenticated": True,
                "role": u.get("role") or "user",
                "level": cur_lv["level"],
                "level_title": cur_lv["title"],
                "level_icon_key": cur_lv["key"],
                "remaining_tokens": tokens,
                "limit_tokens": cur_lv["daily_tokens"],
                "base_limit_tokens": cur_lv["daily_tokens"],
                "used_tokens": 0,
                "reserved_tokens": 0,
                "reset_at": _quota_reset_at(),
                "bonus_tokens": 0,
                "consumption_multiplier_bps": 10000,
                "current_level_growth": growth,
                "economy": {
                    "service_estimates": cur_est,
                    "growth_actions": growth_actions,
                    "progression": {"next_level": nxt_obj},
                    "version": "token_economy_v3",
                },
                "feature_access": {
                    "comment_composer": {"actions": ["stickers", "playlists"], "stickers": {"allowed": True, "max_count": 1}},
                    "midnight_theater": {
                        "announcement_pending": False,
                        "available": True,
                        "direct_entry_enabled": True,
                        "enabled": True,
                        "entry_mode": "direct"
                    }
                }
            })
        else:
            resp = jsonify({
                "object": "user.daily_token_quota",
                "authenticated": False,
                "role": "guest",
                "level": 0,
                "level_title": "游客账号",
                "level_icon_key": "lianqi",
                "remaining_tokens": 0,
                "limit_tokens": 0,
                "base_limit_tokens": 0,
                "used_tokens": 0,
                "reserved_tokens": 0,
                "reset_at": _quota_reset_at(),
                "economy": {
                    "service_estimates": [
                        {"key": "hd_1080p", "title": "1080P 高清播放", "value": "免费不耗词元", "available": True},
                        {"key": "vip_4k", "title": "真 4K 大屏/影院", "value": "注册后词元兑换", "available": False},
                        {"key": "ai_search", "title": "AI 语义找片", "value": "注册每日送词元", "available": True},
                        {"key": "cloud_sync", "title": "多端云同步", "value": "注册后解锁", "available": False},
                    ],
                    "growth_actions": growth_actions,
                    "progression": {
                        "next_level": {
                            "title": "练气1层",
                            "remaining_growth": 0,
                            "daily_token_limit": 20,
                            "service_estimates": [
                                {"key": "daily_tok", "title": "每日词元", "value": "20 词元/天", "available": True},
                                {"key": "invite", "title": "邀请奖励", "value": "双方各 50 词元", "available": True},
                            ],
                        }
                    },
                    "version": "token_economy_v3",
                },
                "feature_access": {
                    "midnight_theater": {
                        "announcement_pending": False,
                        "available": True,
                        "direct_entry_enabled": True,
                        "enabled": True,
                        "entry_mode": "direct"
                    }
                }
            })
        resp.status_code = 200
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    # 7. 播放历史与收藏状态同步（Web / iOS / Android / TV 全端共用同一张 SQLite 表，严格对齐前端 Zod Schema）
    def _lib_iso(ts):
        try:
            t = float(ts or 0)
            if t <= 0:
                t = time.time()
        except Exception:
            t = time.time()
        return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))

    def _lib_hist_item(r):
        cid = str(r.get("cid") or "").strip()
        title = (r.get("title") or "").strip() or cid
        poster = (r.get("poster") or "").strip()
        ep = (r.get("episode") or "").strip()
        pos = max(0, int(float(r.get("position") or 0)))
        dur = max(0, int(float(r.get("duration") or 0)))
        prog = min(100, max(0, int(pos * 100 / dur))) if dur > 0 else 0
        iso = _lib_iso(r.get("updated_at"))
        card = {"id": cid, "variant_id": cid, "title": title, "genres": []}
        if poster:
            card["poster_url"] = poster
        resume = {"position_seconds": pos, "genres": []}
        if ep:
            resume["episode_label"] = ep
            resume["episode_id"] = ep
        if dur > 0:
            resume["duration_seconds"] = dur
        item = {
            "id": f"hist_{cid}",
            "variant_id": cid,
            "title": title,
            "position_seconds": pos,
            "progress": prog,
            "card": card,
            "resume": resume,
            "categories": {"genres": [], "areas": [], "languages": [], "tags": []},
            "watched_at": iso,
            "updated_at": iso,
        }
        if poster:
            item["poster_url"] = poster
        if ep:
            item["episode_label"] = ep
            item["episode_id"] = ep
        if dur > 0:
            item["duration_seconds"] = dur
        return item

    def _lib_fav_item(r):
        cid = str(r.get("cid") or "").strip()
        title = (r.get("title") or "").strip() or cid
        poster = (r.get("poster") or "").strip()
        iso = _lib_iso(r.get("added_at") or r.get("updated_at"))
        card = {"id": cid, "variant_id": cid, "title": title, "genres": []}
        if poster:
            card["poster_url"] = poster
        item = {
            "id": f"fav_{cid}",
            "variant_id": cid,
            "title": title,
            "card": card,
            "categories": {"genres": [], "areas": [], "languages": [], "tags": []},
            "created_at": iso,
            "updated_at": iso,
        }
        if poster:
            item["poster_url"] = poster
        return item

    if subpath == "users/me/library/status":
        u = _me()
        raw_ids = request.args.get("variant_ids") or request.args.get("ids") or ""
        ids = [i.strip() for i in raw_ids.split(",") if i.strip()]
        view = (request.args.get("view") or "").strip().lower()
        items = []
        items_by_vid = {}
        if u and ids:
            uid = u["id"]
            c = KM._conn()
            try:
                for cid in ids:
                    fav_r = c.execute("SELECT added_at FROM favorites WHERE uid=? AND cid=?", (uid, cid)).fetchone()
                    h = c.execute("SELECT cid, title, poster, episode, position, duration, updated_at FROM history WHERE uid=? AND cid=?", (uid, cid)).fetchone()
                    fav = bool(fav_r)
                    ts_val = (h["updated_at"] if h else None) or (fav_r["added_at"] if fav_r else None)
                    item = {"variant_id": cid, "favorite": fav}
                    if ts_val:
                        item["updated_at"] = _lib_iso(ts_val)
                    if h:
                        hd = dict(h)
                        hi = _lib_hist_item(hd)
                        item["resume"] = hi["resume"]
                        if view == "compact":
                            if hd.get("title"):
                                item["title"] = hd["title"]
                        else:
                            item["history"] = hi
                    items.append(item)
                    items_by_vid[cid] = item
            finally:
                c.close()
        out = {
            "object": "user.library.status",
            "items": items,
            "meta": {
                "requested_count": len(ids),
                "returned_count": len(items),
                "cache": {"scope": "user", "ttl_ms": 15000},
            },
        }
        if view == "compact":
            out["view"] = "compact"
        else:
            out["items_by_variant_id"] = items_by_vid
        resp = jsonify(out)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath == "users/me/library/sync" and request.method == "POST":
        u = _me()
        body = request.get_json(silent=True) or {}
        ops = body.get("ops") if isinstance(body, dict) else (body if isinstance(body, list) else [])
        accepted = []
        if u and ops:
            uid = u["id"]
            for op in ops:
                if not isinstance(op, dict):
                    continue
                op_id = op.get("op_id") or op.get("opId")
                op_type = (op.get("type") or "").strip()
                payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
                card_p = payload.get("card") if isinstance(payload.get("card"), dict) else {}
                res_p = payload.get("resume") if isinstance(payload.get("resume"), dict) else (op.get("resume") if isinstance(op.get("resume"), dict) else {})
                vid = (
                    op.get("variant_id") or op.get("variantId") or op.get("cid")
                    or payload.get("variant_id") or payload.get("variantId") or payload.get("cid")
                    or card_p.get("variant_id") or card_p.get("id") or ""
                )
                title = (
                    payload.get("title") or op.get("title") or card_p.get("title") or ""
                )
                poster = (
                    payload.get("poster_url") or payload.get("poster")
                    or op.get("poster_url") or op.get("poster")
                    or card_p.get("poster_url") or ""
                )
                if op_type in ("history_upsert", "resume_set") and vid:
                    ep = (
                        payload.get("episode_label") or payload.get("episode_id") or payload.get("episode")
                        or res_p.get("episode_label") or res_p.get("episodeId") or res_p.get("episode_id") or res_p.get("episode") or ""
                    )
                    pos = (
                        payload.get("position_seconds") if payload.get("position_seconds") is not None else (
                            res_p.get("position_seconds") if res_p.get("position_seconds") is not None else (
                                res_p.get("positionSeconds") if res_p.get("positionSeconds") is not None else (res_p.get("position") or 0)
                            )
                        )
                    )
                    dur = (
                        payload.get("duration_seconds") if payload.get("duration_seconds") is not None else (
                            res_p.get("duration_seconds") if res_p.get("duration_seconds") is not None else (
                                res_p.get("durationSeconds") if res_p.get("durationSeconds") is not None else (res_p.get("duration") or 0)
                            )
                        )
                    )
                    KM.hist_put(
                        uid, vid, title, poster, str(ep or ""),
                        pos or 0, dur or 0,
                        line_id=payload.get("line_id") or res_p.get("lineId") or res_p.get("line_id") or op.get("lineId") or op.get("line_id") or "",
                        line_label=payload.get("line_label") or res_p.get("lineLabel") or res_p.get("line_label") or "",
                        play_from=payload.get("play_from") or res_p.get("playFrom") or res_p.get("play_from") or "",
                    )
                    # 日常观影自动积累成长值（+10 成长/部，每日上限 3 次，1080P 不耗词元）
                    KP.add_growth(uid, "watch", 10, daily_limit=3, ref_key=str(vid))
                elif op_type == "history_delete" and vid:
                    KM.hist_del(uid, vid)
                elif op_type == "history_clear":
                    KM.hist_del(uid, None)
                elif op_type == "favorite_upsert" and vid:
                    KM.fav_add(uid, vid, title, poster)
                elif op_type == "favorite_delete" and vid:
                    KM.fav_del(uid, vid)
                elif op_type == "favorite_clear":
                    c = KM._conn()
                    try:
                        c.execute("DELETE FROM favorites WHERE uid=?", (uid,))
                        c.commit()
                    finally:
                        c.close()
                elif op_type == "favorite_set" and vid:
                    if op.get("favorite"):
                        KM.fav_add(uid, vid, title, poster)
                    else:
                        KM.fav_del(uid, vid)
                if op_id:
                    accepted.append(op_id)
        resp = jsonify({
            "object": "user.library_sync",
            "state": "accepted",
            "queued": len(accepted),
            "accepted_op_ids": accepted,
            "rejected_ops": [],
        })
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath == "users/me/preferences" and request.method == "PUT":
        u = _me()
        d = request.get_json(silent=True) or {}
        if u and "adult_confirmed" in d:
            KM.set_adult(u["id"], bool(d["adult_confirmed"]))
        resp = jsonify({
            "object": "user.preferences",
            "adult_confirmed_at": "2026-11-06T15:00:00.000Z",
            "preferences": {"adult_confirmed": True}
        })
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath == "users/me/favorites":
        u = _me()
        lim = max(1, min(100, int(request.args.get("limit") or 24)))
        q_f = (request.args.get("q") or "").strip().lower()
        raw_rows = KM.fav_list(u["id"]) if u else []
        if q_f:
            raw_rows = [r for r in raw_rows if q_f in (r.get("title") or "").lower()]
        total_cnt = len(raw_rows)
        fmt_items = [_lib_fav_item(r) for r in raw_rows[:lim] if r.get("cid")]
        resp = jsonify({
            "object": "user.favorites.list",
            "items": fmt_items,
            "categories": {
                "kinds": [], "kind_facets": [], "unclassified_count": total_cnt,
                "genres": [], "areas": [], "years": [],
            },
            "meta": {"limit": lim, "returned_count": len(fmt_items), "total_count": total_cnt},
        })
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath == "users/me/history":
        u = _me()
        lim = max(1, min(100, int(request.args.get("limit") or 24)))
        q_h = (request.args.get("q") or "").strip().lower()
        raw_rows = KM.hist_list(u["id"], 200) if u else []
        if q_h:
            raw_rows = [r for r in raw_rows if q_h in (r.get("title") or "").lower()]
        total_cnt = len(raw_rows)
        fmt_items = [_lib_hist_item(r) for r in raw_rows[:lim] if r.get("cid")]
        resp = jsonify({
            "object": "user.watch_history.list",
            "items": fmt_items,
            "categories": {
                "kinds": [], "kind_facets": [], "unclassified_count": total_cnt,
                "genres": [], "areas": [], "years": [],
            },
            "meta": {"limit": lim, "returned_count": len(fmt_items), "total_count": total_cnt},
        })
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath in ("users/me/playlists", "users/me/playlists/saved"):
        u = _me()
        items = KP.playlist_mine(u["id"]) if u else []
        resp = jsonify({"items": items})
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath in ("users/me/invite", "users/me/invite/progress"):
        u = _me()
        if u:
            resp = jsonify(KP.invite_progress(u["id"]))
        else:
            resp = jsonify({"invite_code": "KANJU2026", "invites": 0, "reward_tokens": 0})
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath == "users/anonymous":
        resp = jsonify({
            "object": "user.anonymous_session",
            "authenticated": False,
            "app_experience": clean_exp_dict
        })
        resp.status_code = 201
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    # 午夜剧场本地成人采集源详情 / 选集 / 播放直通（col_adult_<src_id>_<vod_id>）
    if subpath.startswith("catalog/col_adult_") and request.method == "GET":
        if not KM.user_can_adult_source(_me()):
            resp = jsonify({"ok": False, "error": "无权限访问午夜片源，请联系管理员开通"})
            resp.status_code = 403
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        rest = subpath[len("catalog/"):]
        is_eps = rest.endswith("/episodes")
        vid = rest[:-len("/episodes")] if is_eps else (rest[:-len("/detail")] if rest.endswith("/detail") else rest)
        item = KC.get_adult_vod(vid)
        if not item:
            return jsonify({"ok": False, "error": "影片不存在或已下线"}), 404
        first_eps = (item["play_lines"][0].get("episodes") or []) if item.get("play_lines") else []
        ep_objs = []
        for idx, ep in enumerate(first_eps or [{"name": "正片", "url": ""}], start=1):
            ep_objs.append({
                "id": f"ep_{vid}_{idx}",
                "episode_track": "main",
                "key": f"ep_{idx}",
                "title": ep.get("name") or f"第{idx}集",
                "display_name": ep.get("name") or f"第{idx}集",
                "number": idx,
                "episode_number": idx,
                "sequence_index": idx,
                "token": f"tok_{vid}_{idx}",
                "playback_count": len(item.get("play_lines") or []),
                "urls": {},
            })
        yr = int(item["vod_year"]) if (item.get("vod_year") or "").isdigit() else 2025
        if is_eps:
            data = {
                "object": "catalog.episodes",
                "variant_id": vid,
                "title": item["vod_name"],
                "content_kind": "adult",
                "is_adult": True,
                "episode_count": len(ep_objs),
                "available_episode_count": len(ep_objs),
                "episode_pagination": {"offset": 0, "limit": 48, "returned_count": len(ep_objs), "total_count": len(ep_objs), "has_more": False},
                "episodes": ep_objs,
            }
        else:
            data = {
                "object": "catalog.detail",
                "id": vid,
                "variant_id": vid,
                "title": item["vod_name"],
                "content_kind": "adult",
                "is_adult": True,
                "year": yr,
                "area": item.get("vod_area") or "午夜专线",
                "genres": ["18+", item.get("type_name") or "午夜剧场", item.get("source_name") or "成人源"],
                "actors": [a.strip() for a in (item.get("vod_actor") or "").split(",") if a.strip()],
                "directors": [d.strip() for d in (item.get("vod_director") or "").split(",") if d.strip()],
                "poster_url": item.get("vod_pic") or "/favicon.ico",
                "remarks": item.get("vod_remarks") or f"更新至{len(ep_objs)}集",
                "overview": item.get("vod_content") or "",
                "has_playback": True,
                "episode_count": len(ep_objs),
                "available_episode_count": len(ep_objs),
                "episodes": ep_objs,
            }
        resp = jsonify(data)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath.startswith("playback/adult-access/col_adult_") and request.method == "POST":
        vid = subpath[len("playback/adult-access/"):].split("/")[0].strip()
        u_mid = _me()
        if not u_mid:
            resp = jsonify({"ok": False, "error": {"code": "login_required", "message": "请先登录后观看午夜剧场"}})
            resp.status_code = 401
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        if not KM.user_can_adult_source(u_mid):
            resp = jsonify({"ok": False, "error": {"code": "forbidden", "message": "无权限访问午夜片源，请联系管理员开通"}})
            resp.status_code = 403
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        res_mid, err_mid = KM.charge_midnight_movie(u_mid["id"], vid)
        if err_mid:
            resp = jsonify({"ok": False, "error": {"code": "insufficient_tokens", "message": err_mid}})
            resp.status_code = 402
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        charged = int((res_mid or {}).get("charged") or 0)
        resp = jsonify({
            "ok": True,
            "object": "playback.adult_access",
            "variant_id": vid,
            "authorized": True,
            "already_unlocked": bool((res_mid or {}).get("already_unlocked")),
            "quota_delta": {"used_tokens": charged},
        })
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    if subpath.startswith("playback/resolve/tok_col_adult_") and request.method == "GET":
        tok_raw = subpath[len("playback/resolve/tok_"):]
        parts = tok_raw.rsplit("_", 1)
        vid = parts[0]
        ep_idx = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
        u_mid = _me()
        if not u_mid:
            resp = jsonify({"ok": False, "error": {"code": "login_required", "message": "请先登录后观看午夜剧场（每部消耗 50 词元）"}})
            resp.status_code = 401
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        if not KM.user_can_adult_source(u_mid):
            resp = jsonify({"ok": False, "error": {"code": "forbidden", "message": "无权限访问午夜片源，请联系管理员开通"}})
            resp.status_code = 403
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        _, err_mid = KM.charge_midnight_movie(u_mid["id"], vid)
        if err_mid:
            resp = jsonify({"ok": False, "error": {"code": "insufficient_tokens", "message": err_mid}})
            resp.status_code = 402
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        item = KC.get_adult_vod(vid)
        if not item:
            return jsonify({"ok": False, "error": "片源不存在或已失效"}), 404
        # 跨所有已启用的成人采集源聚合同一部影片并实时并发测速：最快源默认排第 1，其余源全部放入「换源」列表
        cross_lines = KC.find_adult_cross_source_lines(item, ep_idx=ep_idx, timeout=4.5)
        line_opts = []
        for p_idx, cl in enumerate(cross_lines):
            u_str = cl["url"]
            uk = cl["url_kind"]
            ref_q = f"&ref={urllib.parse.quote(cl['referer'], safe='')}" if cl.get("referer") else ""
            play_u = (
                f"/proxy?u={urllib.parse.quote(u_str, safe='')}{ref_q}&format=m3u8"
                if uk == "m3u8"
                else (f"/proxy?u={urllib.parse.quote(u_str, safe='')}{ref_q}" if uk == "mp4" else u_str)
            )
            spd = int(cl.get("speed_ms") or 99999)
            spd_tag = f"{spd}ms" if spd < 90000 else "备用"
            fast_badge = " · 极速推荐" if (p_idx == 0 and len(cross_lines) > 1 and spd < 90000) else ""
            ad_badge = "（已去广告）" if uk == "m3u8" else ""
            disp_label = f"{cl['source_name']}{fast_badge} · {spd_tag}{ad_badge}"
            lid = f"col_adult:{cl['source_id']}:{cl['source_key']}:{p_idx+1}"
            line_opts.append({
                "id": lid,
                "playback_source_id": lid,
                "label": disp_label,
                "display_label": disp_label,
                "play_from": cl["play_from"],
                "provider_id": f"local_collector_adult_{cl['source_id']}",
                "resolve_mode": "direct",
                "resolve_required": False,
                "resolved": True,
                "selected": len(line_opts) == 0,
                "default_priority": len(line_opts) == 0,
                "preference_weight": 3000 - p_idx * 10,
                "minimum_user_level": 0,
                "price_multiplier_bps": 0,
                "url": play_u,
                "url_kind": uk,
            })
        best_ln = line_opts[0] if line_opts else {}
        resp = jsonify({
            "object": "playback.resolve",
            "token": f"tok_{tok_raw}",
            "title": item["vod_name"],
            "content_kind": "adult",
            "is_adult": True,
            "playback_source_id": best_ln.get("playback_source_id", ""),
            "provider_id": best_ln.get("provider_id", "local_collector_adult"),
            "play_from": best_ln.get("play_from", ""),
            "url": best_ln.get("url", ""),
            "url_kind": best_ln.get("url_kind", "m3u8"),
            "current_episode": {
                "id": f"ep_{vid}_{ep_idx}",
                "display_name": f"第{ep_idx}集" if ep_idx > 1 else "正片",
                "episode_key": f"ep_{ep_idx}",
                "episode_number": ep_idx,
                "sequence_index": ep_idx,
                "token": f"tok_{tok_raw}",
                "urls": {},
            },
            "line_options": line_opts,
            "view": "compact",
        })
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    # 午夜剧场核心权限与词元消费规则（普通用户每部消耗 50 词元，同影片不重复扣费，管理员免费）
    if subpath == "midnight-theater/access":
        u = _me()
        is_adm = bool(u and u.get("role") == "admin")
        tokens = int(u.get("tokens") or 0) if u else 0
        play_cost = 0 if is_adm else KM.MIDNIGHT_PLAY_COST
        resp = jsonify({
            "object": "midnight_theater.access",
            "dev_no_limit": is_adm,
            "generation_cost_tokens": 10,
            "history_play_cost_tokens": 0,
            "public_play_cost_tokens": play_cost,
            "similar_recommendation_cost_tokens": play_cost,
            "daily_generation_limit": 100,
            "remaining_generations": 100,
            "remaining_tokens": tokens,
            "generation_blocked_reason": None
        })
        resp.status_code = 200
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    if subpath.startswith("midnight-theater/") and subpath.endswith("/play") and request.method == "POST":
        u = _me()
        if not u:
            resp = jsonify({"ok": False, "error": {"code": "login_required", "message": "请先登录后观看午夜剧场（每部消耗 50 词元）"}})
            resp.status_code = 401
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
        bd = request.get_json(silent=True) or {}
        mkey = str(bd.get("variant_id") or bd.get("id") or bd.get("playlist_id") or subpath)
        res_m, err_m = KM.charge_midnight_movie(u["id"], mkey)
        if err_m:
            resp = jsonify({"ok": False, "error": {"code": "insufficient_tokens", "message": err_m}})
            resp.status_code = 402
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp

    if subpath == "midnight-theater/eligibility":
        resp = jsonify({
            "object": "midnight_theater.eligibility",
            "eligible": True,
            "adult_confirmed": True,
            "acknowledged": True
        })
        resp.status_code = 200
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    if subpath == "midnight-theater/eligibility/acknowledge":
        u = _me()
        if u:
            KM.set_adult(u["id"], True)
        resp = jsonify({
            "object": "midnight_theater.eligibility_acknowledgement",
            "acknowledged": True
        })
        resp.status_code = 200
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    if subpath == "midnight-theater/guest/evaluate":
        resp = jsonify({
            "object": "midnight_theater.guest_evaluation",
            "eligible": True,
            "entry_mode": "direct"
        })
        resp.status_code = 200
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    if subpath.startswith("midnight-theater/discovery"):
        u = _me()
        if not u:
            resp = jsonify({"code": "midnight_session_required", "message": "请登录后进入午夜剧场"})
            resp.status_code = 401
            resp.headers["Access-Control-Allow-Origin"] = "*"
            resp.headers["Access-Control-Allow-Credentials"] = "true"
            return resp

        # 先尝试上游
        qs = request.query_string.decode("utf-8")
        full_path = "/v1/" + subpath + (f"?{qs}" if qs else "")
        extra_h = {}
        for hname in ["x-ai-movie-site-host", "x-ai-movie-midnight-access", "authorization", "cookie"]:
            val = request.headers.get(hname)
            if val:
                extra_h[hname] = val
        st, r = up_req(request.method, full_path, extra_headers=extra_h, timeout=15)
        if st < 400 and isinstance(r, dict) and (r.get("history") is not None or r.get("showcase") is not None):
            clean_experience_ads(r)
            if "showcase" in r and isinstance(r["showcase"], list):
                r["showcase"] = [it for it in r["showcase"] if isinstance(it, dict) and it.get("type") != "ad"]
            resp = jsonify(r)
            resp.status_code = st
            resp.headers["Access-Control-Allow-Origin"] = "*"
            resp.headers["Access-Control-Allow-Credentials"] = "true"
            return resp

        # 若上游受限或不可用，本地组装高质量午夜剧场流
        feed_items = []
        d, _ = api_get("/v1/feed/home?scope=public&mode=preview&sections=3&cards=12", ttl=1800)
        if isinstance(d, dict):
            for sec in d.get("sections") or []:
                for card in sec.get("cards") or []:
                    feed_items.append(card)
        resp = jsonify({
            "history": feed_items[:10],
            "watching": feed_items[10:20] if len(feed_items) > 10 else feed_items[:10],
            "history_has_more": False,
            "history_next_cursor": None,
            "watching_has_more": False,
            "watching_next_cursor": None,
            "showcase": feed_items[:8]
        })
        resp.status_code = 200
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        return resp

    qs = request.query_string.decode("utf-8")
    full_path = "/v1/" + subpath + (f"?{qs}" if qs else "")

    extra_h = {}
    for hname in ["x-ai-movie-site-host", "x-ai-movie-midnight-access"]:
        val = request.headers.get(hname)
        if val:
            extra_h[hname] = val
    if request.is_json:
        extra_h["Content-Type"] = "application/json"

    body = request.get_json(silent=True) if request.is_json else (request.get_data() or None)

    st, r = up_req(request.method, full_path, body=body, extra_headers=extra_h, timeout=25)
    if isinstance(r, dict):
        clean_experience_ads(r)

        # 午夜剧场「伦理」保持纯净，不再混入后台成人采集源（成人源统一归口至受权限控制的「片源」专属页）

        # 0. 首页信息流容灾与种子保障（杜绝上游 502/超时导致首页出现“首页内容暂时无法加载”）
        if subpath.startswith("feed/home"):
            if st == 200 and isinstance(r, dict) and r.get("sections") and len(r["sections"]) >= 8:
                try:
                    with open(os.path.join(CACHE_DIR, "home.json"), "w", encoding="utf-8") as f:
                        json.dump(r, f, ensure_ascii=False)
                except Exception:
                    pass
            else:
                fallback_home = None
                for candidate_path in [
                    os.path.join(CACHE_DIR, "home.json"),
                    os.path.join(HERE, "seeds", "home.json")
                ]:
                    if os.path.exists(candidate_path):
                        try:
                            with open(candidate_path, "r", encoding="utf-8") as f:
                                d = json.load(f)
                                if isinstance(d, dict) and d.get("sections"):
                                    fallback_home = d
                                    break
                        except Exception:
                            pass
                if fallback_home:
                    r = fallback_home
                    clean_experience_ads(r)
                    st = 200

        # 0.1 基础运行时配置容灾回退
        if subpath.startswith("runtime/bootstrap"):
            if st == 200 and isinstance(r, dict) and r.get("catalog_ui"):
                try:
                    with open(os.path.join(CACHE_DIR, "bootstrap.json"), "w", encoding="utf-8") as f:
                        json.dump(r, f, ensure_ascii=False)
                except Exception:
                    pass
            else:
                fallback_boot = None
                for candidate_path in [
                    os.path.join(CACHE_DIR, "bootstrap.json"),
                    os.path.join(HERE, "seeds", "bootstrap.json")
                ]:
                    if os.path.exists(candidate_path):
                        try:
                            with open(candidate_path, "r", encoding="utf-8") as f:
                                d = json.load(f)
                                if isinstance(d, dict) and d.get("catalog_ui"):
                                    fallback_boot = d
                                    break
                        except Exception:
                            pass
                if fallback_boot:
                    r = fallback_boot
                    clean_experience_ads(r)
                    st = 200

        # 0.2 站点访问域名兜底
        if subpath.startswith("sites/home-address") and st != 200:
            h_arg = request.args.get("host") or request.host.split(":")[0]
            r = {
                "object": "site.home_address",
                "host": h_arg,
                "address": request.host_url.rstrip("/")
            }
            st = 200

        # 0.3 搜索联想兜底
        if subpath.startswith("suggest") and st != 200:
            q = (request.args.get("query") or request.args.get("q") or "").strip()
            suggestions = []
            if q:
                try:
                    with KM._db() as conn:
                        rows = conn.execute("SELECT DISTINCT title, key FROM catalog_cache WHERE title LIKE ? LIMIT 10", (f"%{q}%",)).fetchall()
                        for row in rows:
                            cid = row["key"].replace("cid:", "")
                            suggestions.append({
                                "label": row["title"],
                                "prompt": row["title"],
                                "target": {"kind": "catalog_variant", "variant_id": cid}
                            })
                except Exception:
                    pass
            if suggestions:
                r = {"object": "suggest.result", "suggestions": suggestions}
                st = 200

        if subpath.startswith("playback/adult-access/"):
            _ADULT_VARIANTS.add(subpath.split("/")[-1])
            if len(_ADULT_VARIANTS) > 5000:
                _ADULT_VARIANTS.clear()

        if subpath.startswith("midnight-theater/discovery"):
            # 过滤掉午夜剧场发现流里的外部推广/博彩广告
            if "showcase" in r and isinstance(r["showcase"], list):
                r["showcase"] = [it for it in r["showcase"] if isinstance(it, dict) and it.get("type") != "ad"]

        # 1. 抓取与缓存片名信息 (用于播放解析时自动匹配本地 4K 与网盘资源)
        if subpath.startswith("catalog/"):
            parts = subpath.split("/")
            if len(parts) >= 2:
                cid = parts[1]
                if "/detail" in subpath:
                    if st == 200 and isinstance(r, dict) and (r.get("content_kind") == "adult" or "18+" in " ".join(str(g) for g in (r.get("genres") or []))):
                        _ADULT_VARIANTS.add(cid)
                    if st == 200 and isinstance(r, dict) and r.get("title"):
                        _CID_TO_TITLE[cid] = r["title"]
                        save_catalog_cache(f"cid:{cid}", r["title"], data=r)
                    elif st != 200 or not isinstance(r, dict):
                        c_info = get_catalog_cache(f"cid:{cid}")
                        if c_info and c_info.get("data_json"):
                            try:
                                r = json.loads(c_info["data_json"])
                                st = 200
                            except Exception:
                                pass
                elif "/episodes" in subpath:
                    if st == 200 and isinstance(r, dict) and r.get("episodes"):
                        m_title = r.get("title") or _CID_TO_TITLE.get(cid) or ""
                        if m_title:
                            _CID_TO_TITLE[cid] = m_title
                            save_catalog_cache(f"cid:{cid}", m_title, data=r)
                        for ep_it in (r.get("episodes") or []):
                            tok = ep_it.get("token")
                            if tok:
                                ep_n = ep_it.get("number") or ep_it.get("sequence_index") or 1
                                ep_t = ep_it.get("title") or ""
                                _EP_TOKEN_MAP[tok] = {
                                    "cid": cid,
                                    "title": m_title,
                                    "ep_num": ep_n,
                                    "ep_title": ep_t
                                }
                                if m_title:
                                    save_catalog_cache(f"tok:{tok}", m_title, ep_num=ep_n)
                    elif st != 200 or not isinstance(r, dict) or not r.get("episodes"):
                        # episodes 上游报错容灾，防止前端“选集加载失败”报错！
                        c_info = get_catalog_cache(f"cid:{cid}")
                        if c_info and c_info.get("data_json"):
                            try:
                                r = json.loads(c_info["data_json"])
                                st = 200
                            except Exception:
                                pass
                        if st != 200:
                            fallback_t = (c_info.get("title") if c_info else "") or _CID_TO_TITLE.get(cid) or "正片"
                            r = {
                                "object": "catalog.episodes",
                                "variant_id": cid,
                                "title": fallback_t,
                                "content_kind": "movie",
                                "episode_count": 1,
                                "available_episode_count": 1,
                                "episode_pagination": {"offset": 0, "limit": 48, "returned_count": 1, "total_count": 1, "has_more": False},
                                "episodes": [{
                                    "id": f"ep_{cid[:16]}",
                                    "episode_track": "main",
                                    "key": "main",
                                    "title": "正片",
                                    "token": f"tok_{cid[:24]}",
                                    "playback_count": 1,
                                    "urls": {}
                                }]
                            }
                            st = 200

        # 2. 核心注入：在播放解析接口中将我们新做的网盘 4K 原画与本地多源 4K 专线置顶前置！
        if subpath.startswith("playback/resolve/"):
            tok = subpath.split("/")[-1]
            ep_info = _EP_TOKEN_MAP.get(tok) or {}
            m_title = ep_info.get("title") or ""
            ep_num = ep_info.get("ep_num") or 1

            if not m_title:
                tok_cache = get_catalog_cache(f"tok:{tok}")
                if tok_cache:
                    m_title = tok_cache.get("title") or ""
                    ep_num = tok_cache.get("ep_num") or ep_num

            cid_from_ref = ""
            ref = request.headers.get("Referer", "")
            if "/player/" in ref:
                try:
                    cid_from_ref = ref.split("/player/")[1].split("?")[0]
                except Exception:
                    pass

            if not m_title and cid_from_ref:
                m_title = _CID_TO_TITLE.get(cid_from_ref) or ""
                if not m_title:
                    cid_cache = get_catalog_cache(f"cid:{cid_from_ref}")
                    if cid_cache:
                        m_title = cid_cache.get("title") or ""
                if not m_title:
                    try:
                        c_d, _ = api_get(f"/v1/catalog/{cid_from_ref}/detail", ttl=3600)
                        if isinstance(c_d, dict) and c_d.get("title"):
                            m_title = c_d["title"]
                            _CID_TO_TITLE[cid_from_ref] = m_title
                            save_catalog_cache(f"cid:{cid_from_ref}", m_title, data=c_d)
                    except Exception:
                        pass

            if not m_title and isinstance(r, dict):
                m_title = r.get("title") or ""
                if not m_title:
                    cur_disp = (r.get("current_episode") or {}).get("display_name") or ""
                    if cur_disp and cur_disp not in ("正片", "抢先版", "预告") and \
                            not re.match(r"^\s*(第\s*\d+\s*[集话期]|EP?\s*\d+|\d+)\s*$", cur_disp, re.I):
                        m_title = cur_disp   # “第1集”这种是集名不是片名，拿去搜网盘只会搜到无关分享

            # 成人/午夜伦理片：网盘与 4K 采集源按片名模糊匹配只会匹配到无关影片，且网盘搜索要十几秒，
            # 会让前端解析超时报“当前线路暂时无法播放”。这类影片直接用上游原线路，不做注入。
            is_adult = False
            try:
                _cd = None
                if cid_from_ref:
                    _cc = get_catalog_cache(f"cid:{cid_from_ref}")
                    if _cc and _cc.get("data_json"):
                        _cd = json.loads(_cc["data_json"])
                    if not isinstance(_cd, dict):
                        _cd, _ = api_get(f"/v1/catalog/{cid_from_ref}/detail", ttl=3600)
                if isinstance(_cd, dict):
                    _gen = " ".join(str(g) for g in (_cd.get("genres") or []))
                    is_adult = (_cd.get("content_kind") == "adult") or ("18+" in _gen)
                if (cid_from_ref and cid_from_ref in _ADULT_VARIANTS) or (ep_info.get("cid") in _ADULT_VARIANTS) or (tok in _ADULT_VARIANTS):
                    is_adult = True
            except Exception:
                pass
            if is_adult:
                u_mid = _me()
                if not u_mid:
                    resp = jsonify({"ok": False, "error": {"code": "login_required", "message": "请先登录后观看午夜剧场（每部消耗 50 词元）"}})
                    resp.status_code = 401
                    resp.headers["Access-Control-Allow-Origin"] = "*"
                    return resp
                mkey = cid_from_ref or ep_info.get("cid") or tok
                _, err_mid = KM.charge_midnight_movie(u_mid["id"], mkey)
                if err_mid:
                    resp = jsonify({"ok": False, "error": {"code": "insufficient_tokens", "message": err_mid}})
                    resp.status_code = 402
                    resp.headers["Access-Control-Allow-Origin"] = "*"
                    return resp
            if is_adult and st == 200 and isinstance(r, dict) and r.get("line_options"):
                # 若后台配置了午夜剧场专属成人采集源 (is_adult=1)，同步追加为午夜剧场备用线路
                try:
                    if m_title:
                        adult_local = KC.build_local_line_options(m_title, episode_index=ep_num, adult_only=True)
                        for cl in adult_local:
                            cl["minimum_user_level"] = 0
                            cl["price_multiplier_bps"] = 0
                            cl["provider_id"] = "local_collector_adult"
                            cl["resolve_mode"] = "direct"
                            cl["resolve_required"] = False
                            cl["resolved"] = True
                            cl["selected"] = False
                            cl["default_priority"] = False
                            r["line_options"].append(cl)
                except Exception:
                    pass
                m_title = ""

            # 关键保障：若上游接口 502/503 或未返回正常播放结构，启动本地应急播放合成机制，绝不报“当前线路暂时无法播放”！
            if st != 200 or not isinstance(r, dict) or "line_options" not in r:
                r = {
                    "object": "playback.resolve",
                    "token": tok,
                    "current_episode": {
                        "id": f"ep_{tok[:16]}",
                        "display_name": "正片",
                        "episode_key": "main",
                        "episode_number": ep_num,
                        "sequence_index": ep_num,
                        "token": tok,
                        "urls": {}
                    },
                    "line_options": [],
                    "view": "compact"
                }
                st = 200

            # ================= 播放线路智能梯队排序系统 =================
            # 顺序要求：
            # 1. 第一：网盘资源（115 / 夸克 / UC）
            # 2. 第二：kanju的4K（上游 Kanju 4K 原画专线）
            # 3. 第三：我们的4K采集源（本地 4K 蓝光采集线路）
            # 4. 第四：普通的采集源（Kanju 普通源 + 本地普通采集源）

            pan_lines = []
            collector_4k_lines = []
            collector_normal_lines = []
            playable_pans = {pt for pt in ("115", "quark") if KPAN.has_playable_pan_account(pt)}
            is_movie = (isinstance(_cd, dict) and _cd.get("content_kind") == "movie") or (r.get("content_kind") == "movie")
            m_year = (_cd.get("year") if isinstance(_cd, dict) else None) or r.get("year")
            hist_cid = cid_from_ref or ep_info.get("cid") or ""
            _u_hist = _me()
            allow_4k = KM.user_can_4k(_u_hist)
            last_hist = None
            try:
                last_hist = KM.hist_get_line(_u_hist["id"] if _u_hist else None, cid=hist_cid, title=m_title)
            except Exception:
                last_hist = None
            pan_shares = []

            if m_title:
                # 并发启动本地采集源搜索与网盘搜盘：TV 端保留完整 5s 搜盘预算确保 4K 网盘必命中，网页/手机端 2.5s 防 8s 超时
                _is_tv_req = bool(request.headers.get("X-TV-Uid"))
                _col_fut = _PAN_POOL.submit(KC.build_local_line_options, m_title, ep_num)
                # 1. 获取网盘资源 (仅对管理员/指定 4K 账号启用，普通用户跳过搜盘直接走最快 1080P 源)
                try:
                    import juchang8_qu as QU
                    pan_shares = [
                        s for s in (_pan_search_budget(m_title, 3.0 if _is_tv_req else 2.0) or [])
                        if (s.get("pan_type") or "quark").lower() in ("115", "quark")
                        and not QU.is_non_4k_text(f"{s.get('quality_tag') or ''} {s.get('title') or ''}")
                    ] if allow_4k else []
                    # 若历史记录里保存了上次播放的网盘分享（如夸克/115），确保该分享一定在候选首位（即使本次搜盘超时或顺序变化）
                    if allow_4k and last_hist and last_hist.get("pan_pwd_id") and (last_hist.get("play_from") or "").startswith("pan_"):
                        lpwd = last_hist["pan_pwd_id"].strip()
                        lpt = last_hist["play_from"][4:].lower()
                        if lpwd and lpt in playable_pans and not any((s.get("pwd_id") or "") == lpwd for s in pan_shares):
                            lpass = ""
                            try:
                                with KPAN._db() as _hc:
                                    _hr = _hc.execute("SELECT passcode, quality_tag, title FROM pan_shares_index WHERE pwd_id=? ORDER BY id DESC LIMIT 1", (lpwd,)).fetchone()
                                    if _hr:
                                        lpass = _hr["passcode"] or ""
                            except Exception:
                                pass
                            pan_shares.insert(0, {
                                "pan_type": lpt,
                                "pwd_id": lpwd,
                                "passcode": lpass,
                                "quality_tag": "上次播放 · 4K原画",
                                "title": m_title,
                            })
                    if pan_shares:
                        # 已绑定账号的网盘优先排在前面，未绑定的排在后面且绝不自动置顶选中
                        pan_shares.sort(key=lambda x: (0 if (x.get("pan_type") or "quark").lower() in playable_pans else 1))
                        for idx, s in enumerate(pan_shares[:4]):
                            ptype = (s.get("pan_type") or "quark").lower()
                            pwd = s.get("pwd_id") or s.get("share_url")
                            tag = s.get("quality_tag") or "4K原画"
                            u_tag = (tag + " " + (s.get("title") or "")).upper()
                            color_hint = ""
                            if "SDR" in u_tag or "MAXPLUS" in u_tag:
                                color_hint = " · SDR色彩真实"
                            elif "HDR10" in u_tag or ("DV" in u_tag and "HDR" in u_tag):
                                color_hint = " · HDR10"
                            elif "DV" in u_tag or "DOVI" in u_tag or "杜比" in u_tag:
                                color_hint = " · 杜比Profile 5(部分浏览器可能偏色)"

                            pname = "夸克" if ptype == "quark" else ("115" if ptype == "115" else "UC")
                            is_bound = ptype in playable_pans
                            label_badge = (
                                f"⚡ {pname}网盘4K原画 · {tag}{color_hint}"
                                if is_bound
                                else f"☁️ {pname}网盘4K原画(未绑定) · {tag}{color_hint}"
                            )
                            line_id = f"local:pan:{ptype}:{idx+1}"
                            if ptype == "115":
                                pan_lines.append({
                                    "default_priority": False,
                                    "id": line_id,
                                    "label": label_badge,
                                    "minimum_user_level": 0,
                                    "play_from": f"pan_{ptype}",
                                    "preference_weight": 4000 - idx * 10,
                                    "price_multiplier_bps": 0,
                                    "provider_id": "local_pan",
                                    "resolve_mode": "direct",
                                    "resolve_required": False,
                                    "resolved": True,
                                    "selected": False,
                                    "url": f"/api/pan/stream/{pwd}.m3u8?pan_type=115&passcode={s.get('passcode', '')}&title={urllib.parse.quote(m_title)}&year={m_year or ''}&ep={ep_num}&cid={urllib.parse.quote(str(hist_cid))}&line_id={urllib.parse.quote(line_id)}&format=m3u8",
                                    "url_kind": "m3u8",
                                    "is_4k": True,
                                    "is_pan": True,
                                    "is_bound": is_bound,
                                    "_pan_pwd_id": pwd,
                                })
                            else:
                                # 夸克 / UC 播放流可能是 m3u8 也可能是 mp4：改为 resolve_ticket 按需解析真实 url_kind，彻底杜绝协议错配
                                ticket_url = _encode_pan_ticket({
                                    "pwd_id": pwd,
                                    "pan_type": ptype,
                                    "passcode": s.get("passcode") or "",
                                    "title": m_title,
                                    "year": m_year,
                                    "cid": hist_cid,
                                    "ep": None if is_movie else ep_num,
                                    "strict": (not is_movie) and bool(ep_num),
                                    "token": tok,
                                    "episode_count": int(r.get("episode_count") or 1),
                                    "id": line_id,
                                    "label": label_badge,
                                    "play_from": f"pan_{ptype}",
                                })
                                pan_lines.append({
                                    "default_priority": False,
                                    "id": line_id,
                                    "label": label_badge,
                                    "minimum_user_level": 0,
                                    "play_from": f"pan_{ptype}",
                                    "preference_weight": 4000 - idx * 10,
                                    "price_multiplier_bps": 0,
                                    "provider_id": "local_pan",
                                    "resolve_mode": "parse",
                                    "resolve_required": True,
                                    "resolved": False,
                                    "selected": False,
                                    "url": ticket_url,
                                    "url_kind": "resolve_ticket",
                                    "is_4k": True,
                                    "is_pan": True,
                                    "is_bound": is_bound,
                                    "_pan_pwd_id": pwd,
                                })
                    else:
                        # 兜底注入引导入口，确保换源抽屉始终展示【☁️ 网盘专线】
                        guide_ptype = "115" if "115" in playable_pans else "quark"
                        guide_ticket = _encode_pan_ticket({
                            "pwd_id": "auto",
                            "pan_type": guide_ptype,
                            "passcode": "",
                            "title": m_title,
                            "ep": None if is_movie else ep_num,
                            "strict": False,
                            "token": tok,
                            "episode_count": int(r.get("episode_count") or 1),
                            "id": "local:pan:quark:guide",
                            "label": "☁️ 夸克/115网盘4K · 全网检索",
                            "play_from": f"pan_{guide_ptype}",
                        })
                        pan_lines.append({
                            "default_priority": False,
                            "id": "local:pan:quark:guide",
                            "label": "☁️ 夸克/115网盘4K · 全网检索",
                            "minimum_user_level": 0,
                            "play_from": f"pan_{guide_ptype}",
                            "preference_weight": 3900,
                            "price_multiplier_bps": 0,
                            "provider_id": "local_pan",
                            "resolve_mode": "parse",
                            "resolve_required": True,
                            "resolved": False,
                            "selected": False,
                            "url": guide_ticket,
                            "url_kind": "resolve_ticket",
                            "is_4k": True,
                            "is_pan": True,
                            "is_bound": False,
                        })
                except Exception:
                    pass

                # 2. 获取并发已完成的本地采集源结果（最多再等 0.8s，绝不拖慢首播）
                try:
                    collector_lines = _col_fut.result(timeout=0.8) or []
                    for idx, c_line in enumerate(collector_lines):
                        c_line["minimum_user_level"] = 0
                        c_line["price_multiplier_bps"] = 0
                        c_line["provider_id"] = "local_collector"
                        c_line["resolve_mode"] = "direct"
                        c_line["resolve_required"] = False
                        c_line["resolved"] = True
                        c_line["selected"] = False
                        c_line["default_priority"] = False
                        if c_line.get("is_4k"):
                            collector_4k_lines.append(c_line)
                        else:
                            collector_normal_lines.append(c_line)
                except Exception:
                    pass

            # 3. 提取并分类上游 4K 与 普通线路（拆分出 剧场8 4K 与 剧场8 普通源）
            raw_upstream_lines = r.get("line_options", []) or []
            juchang8_4k_lines = []
            juchang8_normal_lines = []

            def _is_juchang8_4k(l):
                if not isinstance(l, dict):
                    return False
                if l.get("is_4k") is True:
                    return True
                txt = ((l.get("label") or "") + " " + (l.get("display_label") or "") + " " + (l.get("id") or "") + " " + (l.get("definition") or "")).upper()
                return ("4K" in txt or "2160P" in txt or "UHD" in txt or "原画" in txt or "超清4K" in txt or "蓝光4K" in txt)

            if is_adult:
                r["line_options"] = raw_upstream_lines
                raw_upstream_lines = None
            for l in (raw_upstream_lines or []):
                l["selected"] = False
                l["default_priority"] = False
                if _is_juchang8_4k(l):
                    l["is_4k"] = True
                    juchang8_4k_lines.append(l)
                else:
                    juchang8_normal_lines.append(l)

            # 4. 按权限合并并赋权 + 实时并发测速剔除失效/卡顿源：
            # - 管理员 / 指定 4K 账号：网盘 4K (4000+) -> 剧场8 4K (3000+) -> 采集 4K (2000+) -> 实测最快的直链 1080P (1500-) -> 需二次解析的 ticket 源 (500-)
            # - 其他普通注册用户 / 游客：仅提供实测最快的直链 1080P/高清源，不提供 4K 线路
            def _is_direct_playable(ln):
                u = (ln.get("url") or "").strip()
                return (
                    (ln.get("resolve_mode") == "direct" or not ln.get("resolve_required"))
                    and u.startswith("http")
                    and ln.get("url_kind") != "resolve_ticket"
                )

            def _rank_normal_with_speed(raw_lines):
                direct_lns = [ln for ln in raw_lines if _is_direct_playable(ln)]
                ticket_lns = [ln for ln in raw_lines if not _is_direct_playable(ln)]
                if direct_lns:
                    now_ts = time.time()
                    # 只并发探测前 3 条直链（0.8s 超时，命中 10 分钟内存缓存 0ms）
                    to_probe = []
                    for ln in direct_lns[:3]:
                        u = ln.get("url") or ""
                        hit = _LINE_SPEED_CACHE.get(u)
                        if hit and hit[1] > now_ts:
                            ln["_spd_ms"] = hit[0]
                        else:
                            to_probe.append(ln)
                    if to_probe:
                        with _cf.ThreadPoolExecutor(max_workers=min(len(to_probe), 3)) as _pool:
                            futs = {_pool.submit(KC._probe_stream_ttfb, ln.get("url") or "", 0.8, True): ln for ln in to_probe}
                            for fut, ln in futs.items():
                                try:
                                    ms = fut.result()
                                except Exception:
                                    ms = 99999
                                ln["_spd_ms"] = ms
                                if len(_LINE_SPEED_CACHE) > 2000:
                                    _LINE_SPEED_CACHE.clear()
                                _LINE_SPEED_CACHE[ln.get("url") or ""] = (ms, now_ts + 600)
                    for ln in direct_lns[3:]:
                        hit = _LINE_SPEED_CACHE.get(ln.get("url") or "")
                        ln["_spd_ms"] = hit[0] if (hit and hit[1] > now_ts) else 50000
                    direct_lns.sort(key=lambda x: x.get("_spd_ms", 50000))
                    # 给最快且可达的第 1 条标上实测延迟，失效源 (>90000ms) 自动沉底到 ticket 后面
                    alive_direct = [ln for ln in direct_lns if ln.get("_spd_ms", 50000) < 90000]
                    dead_direct = [ln for ln in direct_lns if ln.get("_spd_ms", 50000) >= 90000]
                    for idx_a, ln in enumerate(alive_direct):
                        ms = ln.get("_spd_ms", 50000)
                        if ms < 50000:
                            base_lbl = (ln.get("label") or ln.get("display_label") or "极速线路").split(" · ")[0]
                            tag = f"{base_lbl} · 极速 {ms}ms" if idx_a == 0 else f"{base_lbl} · {ms}ms"
                            ln["label"] = tag
                            ln["display_label"] = tag
                        ln.pop("_spd_ms", None)
                    for ln in dead_direct:
                        ln.pop("_spd_ms", None)
                    return alive_direct + ticket_lns + dead_direct
                return ticket_lns

            ordered_lines = []
            normal_combined = _rank_normal_with_speed(juchang8_normal_lines + collector_normal_lines)

            if allow_4k:
                for i, l in enumerate(pan_lines):
                    l["preference_weight"] = 4000 - i * 10
                    ordered_lines.append(l)

                for i, l in enumerate(juchang8_4k_lines):
                    l["preference_weight"] = 3000 - i * 10
                    ordered_lines.append(l)

                for i, l in enumerate(collector_4k_lines):
                    l["preference_weight"] = 2000 - i * 10
                    ordered_lines.append(l)

                for i, l in enumerate(normal_combined):
                    l["preference_weight"] = 1000 - i * 10
                    ordered_lines.append(l)
            else:
                for i, l in enumerate(normal_combined):
                    l["preference_weight"] = 2000 - i * 10
                    ordered_lines.append(l)
                # 仅当完全没有普通源时才兜底保留采集/上游线路，避免无法播放
                if not ordered_lines:
                    for i, l in enumerate(collector_4k_lines + juchang8_4k_lines):
                        l["preference_weight"] = 1000 - i * 10
                        ordered_lines.append(l)

            # 5. 确定默认选中并置顶生效的第 1 条线路 (selected / default_priority)：
            # 最高优先级：若播放历史记录了该影片上次播放的片源（如夸克网盘 / 115 / 指定线路），优先精准续播同一片源！
            # 第一优先级：否则仅当该网盘类型确实已绑定可用账号且找到资源时，默认选中对应网盘线路！
            # 第二优先级：否则若有 剧场8 4K，选 剧场8 4K 第 1 条！
            # 第三优先级：否则若有我们的 4K 采集源，选 4K 采集源第 1 条！
            # 第四优先级：最后兜底选中普通采集源第 1 条！
            bound_pan_lines = [l for l in pan_lines if l.get("is_bound")]
            chosen_line = None

            if last_hist and ordered_lines:
                lh_pwd = (last_hist.get("pan_pwd_id") or "").strip()
                lh_id = (last_hist.get("line_id") or "").strip()
                lh_pf = (last_hist.get("play_from") or "").strip()
                lh_lbl = (last_hist.get("line_label") or "").strip()

                def _usable(ln):
                    return (not ln.get("is_pan")) or bool(ln.get("is_bound"))

                # 1) 精确匹配网盘 share pwd_id（最精准，不受线路排序变化影响）
                if lh_pwd:
                    for ln in ordered_lines:
                        if _usable(ln) and (ln.get("_pan_pwd_id") or "") == lh_pwd:
                            chosen_line = ln
                            break
                # 2) 精确匹配 line_id
                if not chosen_line and lh_id:
                    for ln in ordered_lines:
                        if _usable(ln) and (ln.get("id") or "") == lh_id:
                            chosen_line = ln
                            break
                # 3) 匹配 play_from（例如 pan_quark / pan_115 / pan_uc）
                if not chosen_line and lh_pf:
                    for ln in ordered_lines:
                        if _usable(ln) and (ln.get("play_from") or "") == lh_pf:
                            chosen_line = ln
                            break
                # 4) 匹配 label
                if not chosen_line and lh_lbl:
                    for ln in ordered_lines:
                        if _usable(ln) and (ln.get("label") or "") == lh_lbl:
                            chosen_line = ln
                            break

                # 命中上次片源时，将其置顶到第 1 位，确保所有端（TV/Web/App）均默认续播上次片源
                if chosen_line:
                    ordered_lines = [chosen_line] + [x for x in ordered_lines if x is not chosen_line]
                    chosen_line["preference_weight"] = 5000

            for ln in ordered_lines:
                ln.pop("_pan_pwd_id", None)

            if not chosen_line:
                if allow_4k and bound_pan_lines:
                    chosen_line = bound_pan_lines[0]
                elif allow_4k and juchang8_4k_lines:
                    chosen_line = juchang8_4k_lines[0]
                elif allow_4k and collector_4k_lines:
                    chosen_line = collector_4k_lines[0]
                elif normal_combined:
                    chosen_line = normal_combined[0]
                elif ordered_lines:
                    chosen_line = ordered_lines[0]

            if chosen_line and not is_adult:
                chosen_line["selected"] = True
                chosen_line["default_priority"] = True

            if not is_adult:
                r["line_options"] = ordered_lines

    if isinstance(r, (dict, list)):
        resp = jsonify(r)
    else:
        resp = Response(str(r), status=st, content_type="application/json")
    resp.status_code = st
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Credentials"] = "true"
    return resp



# ---- 播放解析时间预算：网盘搜索超过预算就先跳过，后台继续搜，结果进缓存，下次打开即可用 ----
import concurrent.futures as _cf
_PAN_POOL = _cf.ThreadPoolExecutor(max_workers=4)
_LINE_SPEED_CACHE = {}
_PAN_INFLIGHT = {}
_ADULT_VARIANTS = set()


def _pan_search_budget(title, budget):
    fut = _PAN_INFLIGHT.get(title)
    if fut is None or (fut.done() and fut.exception() is not None):
        fut = _PAN_POOL.submit(KPAN.search_pan_shares, title)
        _PAN_INFLIGHT[title] = fut
    try:
        res = fut.result(timeout=budget)
    except _cf.TimeoutError:
        print(f"[KanjuPan] 《{title}》网盘搜索超过 {budget}s，本次先跳过，后台继续", flush=True)
        return []
    except Exception:
        _PAN_INFLIGHT.pop(title, None)
        return []
    if len(_PAN_INFLIGHT) > 200:
        _PAN_INFLIGHT.clear()
    else:
        _PAN_INFLIGHT.pop(title, None)
    return res or []


@app.route("/api/pan/stream/<path:pwd_id>")
def api_pan_stream_play(pwd_id):
    """网盘 4K 直链取流中继播放，支持就地代理转写、智能平滑降级与全网搜盘"""
    pan_type = request.args.get("pan_type", "")
    title = request.args.get("title", "")
    fmt = request.args.get("format", "")
    from flask import redirect
    
    # 剥离 URL 文件后缀，提取标准 pwd_id
    if pwd_id.endswith(".m3u8"):
        pwd_id = pwd_id[:-5]
        if not fmt:
            fmt = "m3u8"
    elif pwd_id.endswith(".mp4"):
        pwd_id = pwd_id[:-4]
        if not fmt:
            fmt = "mp4"

    if not pan_type:
        pan_type = "115" if fmt == "m3u8" else "quark"
    
    # 自动搜盘
    if pwd_id == "auto" and title:
        try:
            auto_shares = [
                s for s in (KPAN.search_pan_shares(title) or [])
                if (s.get("pan_type") or "").lower() in ("115", "quark")
            ]
            if auto_shares:
                pwd_id = auto_shares[0].get("pwd_id") or auto_shares[0].get("share_url")
                pan_type = auto_shares[0].get("pan_type") or pan_type
        except Exception as e:
            print(f"[KanjuPan] auto search error: {e}")

    passcode = request.args.get("passcode", "").strip()
    if not passcode and pwd_id:
        # 从 pan_shares_index 查询已索引保存的提取码
        try:
            with KPAN._db() as conn:
                row = conn.execute("SELECT passcode, pan_type FROM pan_shares_index WHERE pwd_id=? ORDER BY id DESC LIMIT 1", (pwd_id,)).fetchone()
                if row:
                    if row["passcode"]:
                        passcode = row["passcode"]
                    if not request.args.get("pan_type") and row["pan_type"]:
                        pan_type = row["pan_type"]
        except Exception:
            pass

    res = {}
    try:
        KPAN.set_preferred_episode(request.args.get("ep"), year=request.args.get("year"), title=title)
        res = KPAN.parse_pan_video_link(pwd_id, pan_type, passcode=passcode)
    except Exception as e:
        res = {"ok": False, "error": str(e)}
    finally:
        try:
            KPAN.set_preferred_episode(None, year=None, title=None)
        except Exception:
            pass

    if res.get("ok"):
        target_url = res.get("stream_url")
        if not target_url and res.get("files"):
            target_url = res["files"][0].get("stream_url") or res["files"][0].get("url")
        if target_url:
            # 记住本次实际播放成功的 115/网盘直链片源，供播放历史续播时恢复同一片源
            try:
                u_cur = _me()
                KM.hist_save_line(
                    u_cur["id"] if u_cur else 0,
                    cid=request.args.get("cid") or "",
                    title=title,
                    line_id=request.args.get("line_id") or f"local:pan:{pan_type}:1",
                    line_label="",
                    play_from=f"pan_{pan_type}",
                    pan_pwd_id=pwd_id,
                )
            except Exception:
                pass
            ref = _pan_ref_for(pan_type, target_url)
            res_kind = (res.get("url_kind") or "").lower()
            is_m3u8_target = (".m3u8" in target_url.lower()) or (res_kind == "m3u8") or (not res_kind and fmt == "m3u8")
            needs_proxy = (pan_type in ("115", "quark", "uc")) or any(
                k in target_url.lower() for k in ("115", "quark", "cpats", "uc.cn", "ucweb.com")
            )

            # 真正的 m3u8 清单直接就地代理重写并直出（内部已做魔数校验，误判为二进制时自动透传）
            if is_m3u8_target and needs_proxy and target_url.startswith("http"):
                return proxy_m3u8_directly(target_url, ref)

            # 网盘 MP4/原画直链统一通过本地 /proxy 代理，确保注入最新 Cookie / UA 并支持 Range 拖动
            if needs_proxy and target_url.startswith("http"):
                proxy_url = f"/proxy?u={urllib.parse.quote(target_url, safe='')}&ref={urllib.parse.quote(ref, safe='')}"
                resp = redirect(proxy_url, code=302)
                resp.headers["Access-Control-Allow-Origin"] = "*"
                return resp
            resp = redirect(target_url, code=302)
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
                
    # 网盘未提取到真 4K 流时直接返回 502，交由前端播放器严格按既定梯队顺序切换（下一条网盘4K -> 剧场8 4K -> 本地4K采集 -> 普通1080P采集），绝不用 1080P 采集源冒充网盘 4K
    print(f"[KanjuPan] 网盘真4K直链未提取成功({res.get('error')})，返回 502 交由播放器按顺序切换下一条线路: {title}")
    resp = jsonify({"error": "未能提取网盘真4K播放流", "detail": res.get("error"), "hint": "可前往 /admin 扫码登录网盘 SVIP 账号"})
    resp.status_code = 502
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


# ================= 看剧AI 后台管理系统 =================

def _admin_required(f):
    @functools.wraps(f)
    def decorated(*args, **kwargs):
        u = _me()
        if not u or u.get("role") != "admin":
            return jsonify({"ok": False, "error": "无管理员权限，请先以管理员账号登录", "code": "admin_required"}), 403
        return f(*args, **kwargs)
    return decorated


@app.route("/admin")
@app.route("/admin/<path:subpath>")
def serve_admin_page(subpath=""):
    return send_from_directory(os.path.join(HERE, "static"), "admin.html")


@app.route("/api/admin/login", methods=["POST"])
def api_admin_login():
    d = request.get_json(silent=True) or request.form
    acc = (d.get("account") or "").strip()
    pwd = d.get("password") or ""
    u, err = KM.verify_user(acc, pwd)
    if err or not u:
        return jsonify({"ok": False, "error": err or "账号或密码错误"}), 401
    if u.get("role") != "admin":
        return jsonify({"ok": False, "error": "该账号不是管理员账号，无法登录后台"}), 403
    sid = KM.new_session(u["id"])
    resp = jsonify({"ok": True, "user": KM.public_user(u), "sid": sid})
    _set_sid(resp, sid)
    return resp


@app.route("/api/admin/logout", methods=["POST"])
def api_admin_logout():
    KM.drop_session(_sid())
    resp = jsonify({"ok": True})
    resp.delete_cookie(COOKIE)
    resp.delete_cookie("ai_movie_session")
    return resp


@app.route("/api/admin/me")
def api_admin_me():
    u = _me()
    if not u or u.get("role") != "admin":
        return jsonify({"ok": False, "user": None, "logged_in": False})
    return jsonify({"ok": True, "user": KM.public_user(u), "logged_in": True})


@app.route("/api/admin/overview")
@_admin_required
def api_admin_overview():
    stats = KM.get_admin_stats()
    base = pick_base() or ""
    cache_files = os.listdir(CACHE_DIR) if os.path.exists(CACHE_DIR) else []
    cache_size = sum(os.path.getsize(os.path.join(CACHE_DIR, f)) for f in cache_files if os.path.isfile(os.path.join(CACHE_DIR, f)))
    return jsonify({
        "ok": True,
        "stats": stats,
        "upstream_base": base,
        "cache_files_count": len(cache_files),
        "cache_size_mb": round(cache_size / (1024 * 1024), 2)
    })


@app.route("/api/admin/users")
@_admin_required
def api_admin_users():
    q = request.args.get("q", "").strip()
    page = int(request.args.get("page", 1))
    limit = int(request.args.get("limit", 50))
    users, total = KM.list_users(q=q, page=page, limit=limit)
    return jsonify({"ok": True, "users": users, "total": total, "page": page, "limit": limit})


@app.route("/api/admin/users/<int:uid>/adjust-tokens", methods=["POST"])
@_admin_required
def api_admin_adjust_tokens(uid):
    d = request.get_json(silent=True) or {}
    delta = int(d.get("delta") or 0)
    reason = d.get("reason") or "管理员手工调整"
    bal = KM.update_user_tokens(uid, delta, reason)
    return jsonify({"ok": True, "balance": bal})


@app.route("/api/admin/users/<int:uid>/reset-password", methods=["POST"])
@_admin_required
def api_admin_reset_password(uid):
    d = request.get_json(silent=True) or {}
    new_pwd = d.get("new_password") or ""
    if len(new_pwd) < 6:
        return jsonify({"ok": False, "error": "密码至少 6 位"}), 400
    KM.reset_user_password(uid, new_pwd)
    return jsonify({"ok": True})


@app.route("/api/admin/users/<int:uid>/toggle-status", methods=["POST"])
@_admin_required
def api_admin_toggle_status(uid):
    if KM.is_owner_uid(uid):
        return jsonify({"ok": False, "error": "站长账号 hackjown 不能被禁用、删除或降级"}), 400
    st = KM.toggle_user_status(uid)
    return jsonify({"ok": True, "new_status": st})


@app.route("/api/admin/users/<int:uid>/set-role", methods=["POST"])
@_admin_required
def api_admin_set_role(uid):
    if KM.is_owner_uid(uid):
        return jsonify({"ok": False, "error": "站长账号 hackjown 不能被禁用、删除或降级"}), 400
    d = request.get_json(silent=True) or {}
    role = d.get("role") or "user"
    KM.set_user_role(uid, role)
    return jsonify({"ok": True})


@app.route("/api/admin/users/<int:uid>/set-4k", methods=["POST"])
@_admin_required
def api_admin_set_4k(uid):
    d = request.get_json(silent=True) or {}
    enabled = bool(d.get("can_4k"))
    KM.set_user_4k(uid, enabled)
    return jsonify({"ok": True, "can_4k": 1 if enabled else 0})


@app.route("/api/admin/users/<int:uid>/set-adult-source", methods=["POST"])
@_admin_required
def api_admin_set_adult_source(uid):
    d = request.get_json(silent=True) or {}
    enabled = bool(d.get("can_adult_source"))
    KM.set_user_adult_source(uid, enabled)
    return jsonify({"ok": True, "can_adult_source": 1 if enabled else 0})


@app.route("/api/admin/users/<int:uid>", methods=["DELETE"])
@_admin_required
def api_admin_delete_user(uid):
    if KM.is_owner_uid(uid):
        return jsonify({"ok": False, "error": "站长账号 hackjown 不能被禁用、删除或降级"}), 400
    KM.delete_user(uid)
    return jsonify({"ok": True})


@app.route("/api/admin/comments")
@_admin_required
def api_admin_comments():
    c = KM._conn()
    rows = [dict(r) for r in c.execute("SELECT id, cid, uid, nickname, body, at FROM comments ORDER BY id DESC LIMIT 100").fetchall()]
    c.close()
    return jsonify({"ok": True, "comments": rows})


@app.route("/api/admin/comments/<int:cid>", methods=["DELETE"])
@_admin_required
def api_admin_delete_comment(cid):
    c = KM._conn()
    c.execute("DELETE FROM comments WHERE id=?", (cid,))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/admin/playlists")
@_admin_required
def api_admin_playlists():
    c = KM._conn()
    rows = [dict(r) for r in c.execute("SELECT id, uid, name, descr, is_public, share_code, created_at FROM playlists ORDER BY id DESC LIMIT 100").fetchall()]
    c.close()
    return jsonify({"ok": True, "playlists": rows})


@app.route("/api/admin/playlists/<int:pid>", methods=["DELETE"])
@_admin_required
def api_admin_delete_playlist(pid):
    c = KM._conn()
    c.execute("DELETE FROM playlist_items WHERE playlist_id=?", (pid,))
    c.execute("DELETE FROM playlists WHERE id=?", (pid,))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/admin/invites", methods=["GET", "POST"])
@_admin_required
def api_admin_invites():
    if request.method == "GET":
        return jsonify({"ok": True, "codes": sorted(list(KM.INVITE_CODES))})
    d = request.get_json(silent=True) or {}
    code = (d.get("code") or "").strip().upper()
    if not code:
        return jsonify({"ok": False, "error": "邀请码不能为空"}), 400
    KM.INVITE_CODES.add(code)
    return jsonify({"ok": True, "codes": sorted(list(KM.INVITE_CODES))})


@app.route("/api/admin/invites/<string:code>", methods=["DELETE"])
@_admin_required
def api_admin_delete_invite(code):
    c = code.strip().upper()
    if c in KM.INVITE_CODES:
        KM.INVITE_CODES.remove(c)
    return jsonify({"ok": True, "codes": sorted(list(KM.INVITE_CODES))})


# ---------------- 1. 全站公告管理 (增删改查、弹窗/横幅/侧栏、开关) ----------------

@app.route("/api/admin/announcements", methods=["GET", "POST"])
@_admin_required
def api_admin_announcements():
    if request.method == "GET":
        popup_enabled = str(KP.settings_get("announcement_popup_enabled", "1")).strip() != "0"
        version_label = (KP.settings_get("announcement_version", "JUCHANG8") or "JUCHANG8").strip()
        return jsonify({
            "ok": True,
            "popup_enabled": popup_enabled,
            "version": version_label,
            "announcements": KP.announcements_list(include_inactive=True),
        })
    d = request.get_json(silent=True) or {}
    title = (d.get("title") or "").strip()
    body = (d.get("body") or d.get("content") or "").strip()
    a_type = (d.get("type") or "latest").strip()
    link_url = (d.get("link_url") or d.get("target_url") or "").strip()
    sort_order = int(d.get("sort_order") or 0)
    is_active = int(d.get("is_active", 1))
    if not title or not body:
        return jsonify({"ok": False, "error": "标题和内容不能为空"}), 400
    item = KP.announcements_create(title, body, a_type=a_type, link_url=link_url, is_active=is_active, sort_order=sort_order)
    return jsonify({"ok": True, "item": item, "announcements": KP.announcements_list(include_inactive=True)})


@app.route("/api/admin/announcements/config", methods=["POST"])
@_admin_required
def api_admin_announcements_config():
    d = request.get_json(silent=True) or {}
    if "popup_enabled" in d:
        KP.settings_set("announcement_popup_enabled", "1" if d.get("popup_enabled") else "0")
    if "version" in d and str(d.get("version") or "").strip():
        KP.settings_set("announcement_version", str(d.get("version")).strip()[:32])
    return jsonify({
        "ok": True,
        "popup_enabled": str(KP.settings_get("announcement_popup_enabled", "1")).strip() != "0",
        "version": (KP.settings_get("announcement_version", "JUCHANG8") or "JUCHANG8").strip(),
    })


@app.route("/api/admin/announcements/<int:aid>/update", methods=["POST", "PUT"])
@_admin_required
def api_admin_announcements_update(aid):
    d = request.get_json(silent=True) or {}
    item = KP.announcements_update(
        aid,
        title=d.get("title"),
        body=d.get("body") or d.get("content"),
        a_type=d.get("type"),
        link_url=d.get("link_url") or d.get("target_url"),
        is_active=d.get("is_active"),
        sort_order=d.get("sort_order")
    )
    if not item:
        return jsonify({"ok": False, "error": "公告不存在"}), 404
    return jsonify({"ok": True, "item": item, "announcements": KP.announcements_list(include_inactive=True)})


@app.route("/api/admin/announcements/<int:aid>/toggle", methods=["POST"])
@_admin_required
def api_admin_announcements_toggle(aid):
    item = KP.announcements_toggle(aid)
    if not item:
        return jsonify({"ok": False, "error": "公告不存在"}), 404
    return jsonify({"ok": True, "item": item, "announcements": KP.announcements_list(include_inactive=True)})


@app.route("/api/admin/announcements/<int:aid>", methods=["DELETE"])
@_admin_required
def api_admin_announcements_delete(aid):
    KP.announcements_delete(aid)
    return jsonify({"ok": True, "announcements": KP.announcements_list(include_inactive=True)})


# ---------------- 2. 侧边栏与主导航管理 (增删改查、分组、开关) ----------------

@app.route("/api/admin/sidebar", methods=["GET", "POST"])
@_admin_required
def api_admin_sidebar():
    if request.method == "GET":
        section = request.args.get("section")
        return jsonify({"ok": True, "items": KP.sidebar_list(include_inactive=True, section=section)})
    d = request.get_json(silent=True) or {}
    title = (d.get("title") or "").strip()
    url = (d.get("url") or d.get("path") or "").strip()
    target = "_blank" if d.get("is_external") else (d.get("target") or "_self")
    badge = (d.get("badge_text") or d.get("badge") or "").strip()
    if not title or not url:
        return jsonify({"ok": False, "error": "标题和链接地址不能为空"}), 400
    item = KP.sidebar_create(
        section=d.get("section") or "nav",
        title=title,
        subtitle=(d.get("subtitle") or "").strip(),
        icon=(d.get("icon") or "").strip(),
        url=url,
        target=target,
        badge_text=badge,
        sort_order=int(d.get("sort_order") or 0),
        is_active=int(d.get("is_active", 1)),
        extra_data=d.get("extra_data") or ""
    )
    return jsonify({"ok": True, "item": item, "items": KP.sidebar_list(include_inactive=True)})


@app.route("/api/admin/sidebar/<int:sid>/update", methods=["POST", "PUT"])
@_admin_required
def api_admin_sidebar_update(sid):
    d = request.get_json(silent=True) or {}
    target = "_blank" if d.get("is_external") else d.get("target")
    item = KP.sidebar_update(
        sid,
        section=d.get("section"),
        title=d.get("title"),
        subtitle=d.get("subtitle"),
        icon=d.get("icon"),
        url=d.get("url") or d.get("path"),
        target=target,
        badge_text=d.get("badge_text") or d.get("badge"),
        sort_order=d.get("sort_order"),
        is_active=d.get("is_active"),
        extra_data=d.get("extra_data")
    )
    if not item:
        return jsonify({"ok": False, "error": "项目不存在"}), 404
    return jsonify({"ok": True, "item": item, "items": KP.sidebar_list(include_inactive=True)})


@app.route("/api/admin/sidebar/<int:sid>/toggle", methods=["POST"])
@_admin_required
def api_admin_sidebar_toggle(sid):
    item = KP.sidebar_toggle(sid)
    if not item:
        return jsonify({"ok": False, "error": "项目不存在"}), 404
    return jsonify({"ok": True, "item": item, "items": KP.sidebar_list(include_inactive=True)})


@app.route("/api/admin/sidebar/<int:sid>", methods=["DELETE"])
@_admin_required
def api_admin_sidebar_delete(sid):
    KP.sidebar_delete(sid)
    return jsonify({"ok": True, "items": KP.sidebar_list(include_inactive=True)})


# ---------------- 3. 全局站点配置系统 (KV 设定) ----------------

@app.route("/api/admin/settings", methods=["GET", "POST"])
@_admin_required
def api_admin_settings():
    if request.method == "GET":
        return jsonify({"ok": True, "settings": KP.settings_get_all()})
    d = request.get_json(silent=True) or {}
    updated = KP.settings_set_many(d)
    return jsonify({"ok": True, "settings": updated})


# ---------------- 4. 用户反馈与工单管理 ----------------

@app.route("/api/admin/feedback", methods=["GET"])
@_admin_required
def api_admin_feedback():
    limit = int(request.args.get("limit", 50))
    offset = int(request.args.get("offset", 0))
    res = KP.feedback_list(limit=limit, offset=offset)
    return jsonify({"ok": True, **res})


@app.route("/api/admin/feedback/<int:fid>/status", methods=["POST"])
@_admin_required
def api_admin_feedback_status(fid):
    d = request.get_json(silent=True) or {}
    status = d.get("status", "resolved")
    KP.feedback_status(fid, status=status)
    return jsonify({"ok": True})


@app.route("/api/admin/feedback/<int:fid>", methods=["DELETE"])
@_admin_required
def api_admin_feedback_delete(fid):
    KP.feedback_delete(fid)
    return jsonify({"ok": True})


@app.route("/api/admin/cache/clear", methods=["POST"])
@_admin_required
def api_admin_cache_clear():
    count = 0
    if os.path.exists(CACHE_DIR):
        for f in os.listdir(CACHE_DIR):
            if f.endswith(".json") and not f.startswith("bootstrap"):
                try:
                    os.remove(os.path.join(CACHE_DIR, f))
                    count += 1
                except Exception:
                    pass
    return jsonify({"ok": True, "cleared_count": count})


@app.route("/api/admin/upstream/test", methods=["POST"])
@_admin_required
def api_admin_upstream_test():
    base = pick_base()
    t0 = time.time()
    st, r = up_req("GET", "/v1/sites/home-address?host=juchang8.com", timeout=8)
    lat = int((time.time() - t0) * 1000)
    return jsonify({
        "ok": True,
        "base": base,
        "base_status": st,
        "latency_ms": lat,
        "resolve_ok": True
    })


# ---------------- 采集源与 4K 调度管理 ----------------

@app.route("/api/admin/collector/sources", methods=["GET"])
@_admin_required
def api_admin_collector_list():
    return jsonify({"ok": True, "sources": KC.list_sources(include_disabled=True)})


@app.route("/api/admin/collector/sources", methods=["POST"])
@_admin_required
def api_admin_collector_add():
    d = request.get_json(silent=True) or request.form
    name = (d.get("name") or "").strip()
    url = (d.get("api_url") or "").strip()
    is_4k = bool(d.get("is_4k"))
    is_adult = bool(d.get("is_adult"))
    weight = int(d.get("weight") or 50)
    mapping = d.get("category_mapping") or "{}"
    if not name or not url:
        return jsonify({"ok": False, "error": "源名称和接口地址不能为空"}), 400
    key = KC.add_source(name, url, is_4k=is_4k, is_custom=1, weight=weight, category_mapping=mapping, is_adult=is_adult)
    return jsonify({"ok": True, "key": key, "sources": KC.list_sources()})


@app.route("/api/admin/collector/sources/<int:sid>/toggle", methods=["POST"])
@_admin_required
def api_admin_collector_toggle(sid):
    KC.toggle_source(sid)
    return jsonify({"ok": True, "sources": KC.list_sources()})


@app.route("/api/admin/collector/sources/<int:sid>/test", methods=["POST"])
@_admin_required
def api_admin_collector_test(sid):
    lat = KC.test_source_latency(sid)
    return jsonify({"ok": True, "latency_ms": lat, "sources": KC.list_sources()})


@app.route("/api/admin/collector/sources/<int:sid>", methods=["DELETE"])
@_admin_required
def api_admin_collector_delete(sid):
    KC.delete_source(sid)
    return jsonify({"ok": True, "sources": KC.list_sources()})


@app.route("/api/admin/collector/search", methods=["POST"])
@_admin_required
def api_admin_collector_search():
    d = request.get_json(silent=True) or request.form
    wd = (d.get("wd") or "").strip()
    if not wd:
        return jsonify({"ok": False, "error": "请输入搜索片名"}), 400
    res = KC.search_all_sources(wd)
    return jsonify({"ok": True, "results": res})


# ---------------- 网盘扫码登录与视频解析管理 ----------------

@app.route("/api/admin/pan/accounts", methods=["GET"])
@_admin_required
def api_admin_pan_list():
    return jsonify({"ok": True, "accounts": KPAN.list_pan_accounts()})


@app.route("/api/admin/pan/accounts", methods=["POST"])
@_admin_required
def api_admin_pan_save():
    d = request.get_json(silent=True) or request.form
    ptype = (d.get("pan_type") or "115").lower()
    name = (d.get("name") or f"{ptype.upper()}账号").strip()
    cookie = (d.get("cookie") or "").strip()
    if not cookie:
        return jsonify({"ok": False, "error": "Cookie 不能为空"}), 400
    KPAN.save_pan_account_manual(ptype, name, cookie)
    return jsonify({"ok": True, "accounts": KPAN.list_pan_accounts()})


@app.route("/api/admin/pan/accounts/<int:aid>", methods=["DELETE"])
@_admin_required
def api_admin_pan_delete(aid):
    KPAN.delete_pan_account(aid)
    return jsonify({"ok": True, "accounts": KPAN.list_pan_accounts()})


@app.route("/api/admin/pan/qr/create", methods=["POST"])
@_admin_required
def api_admin_pan_qr_create():
    d = request.get_json(silent=True) or request.form
    ptype = (d.get("pan_type") or "115").lower()
    if ptype == "115":
        res = KPAN.create_qr_115()
    elif ptype == "quark":
        res = KPAN.create_qr_quark()
    elif ptype == "uc":
        res = KPAN.create_qr_uc()
    else:
        return jsonify({"ok": False, "error": "不支持的网盘类型"}), 400
    return jsonify(res)


@app.route("/api/admin/pan/qr/status", methods=["GET"])
@_admin_required
def api_admin_pan_qr_status():
    session_id = request.args.get("session_id") or ""
    if not session_id:
        return jsonify({"ok": False, "error": "缺少 session_id"}), 400
    res = KPAN.get_qr_session_status(session_id)
    return jsonify(res)


@app.route("/api/admin/pan/parse", methods=["POST"])
@_admin_required
def api_admin_pan_parse():
    d = request.get_json(silent=True) or request.form
    url = (d.get("url") or "").strip()
    ptype = d.get("pan_type")
    if not url:
        return jsonify({"ok": False, "error": "请输入网盘分享链接或资源代码"}), 400
    res = KPAN.parse_pan_video_link(url, ptype)
    return jsonify(res)


@app.route("/api/pan/parse", methods=["POST"])
def api_public_pan_parse():
    """前台播放器直接解析网盘链接"""
    d = request.get_json(silent=True) or request.form
    url = (d.get("url") or "").strip()
    ptype = d.get("pan_type")
    if not url:
        return jsonify({"ok": False, "error": "请输入网盘分享链接"}), 400
    res = KPAN.parse_pan_video_link(url, ptype)
    return jsonify(res)


@app.route("/api/admin/pan/stats", methods=["GET"])
@_admin_required
def api_admin_pan_stats():
    return jsonify({"ok": True, "stats": KPAN.get_transfer_stats()})


@app.route("/api/admin/pan/shares", methods=["GET"])
@_admin_required
def api_admin_pan_shares_list():
    return jsonify({"ok": True, "shares": KPAN.list_indexed_shares(limit=100)})


@app.route("/api/admin/pan/shares", methods=["POST"])
@_admin_required
def api_admin_pan_shares_add():
    d = request.get_json(silent=True) or request.form
    kw = (d.get("keyword") or "").strip()
    ptype = (d.get("pan_type") or "quark").strip()
    url = (d.get("share_url") or "").strip()
    title = (d.get("title") or "").strip()
    tag = (d.get("quality_tag") or "4K原画").strip()
    if not kw or not url:
        return jsonify({"ok": False, "error": "片名和网盘链接不能为空"}), 400
    KPAN.add_indexed_share(kw, ptype, url, title=title, quality_tag=tag)
    return jsonify({"ok": True, "shares": KPAN.list_indexed_shares()})


@app.route("/api/admin/pan/shares/<int:sid>", methods=["DELETE"])
@_admin_required
def api_admin_pan_shares_del(sid):
    KPAN.delete_indexed_share(sid)
    return jsonify({"ok": True, "shares": KPAN.list_indexed_shares()})


@app.route("/api/admin/pan/purge", methods=["POST"])
@_admin_required
def api_admin_pan_purge():
    d = request.get_json(silent=True) or {}
    force = bool(d.get("force_all"))
    res = KPAN.purge_expired_transfers(force_all=force)
    return jsonify(res)


@app.route("/api/pan/auto_search", methods=["POST"])
def api_pan_auto_search():
    """前台自动查询匹配的网盘 4K 资源"""
    d = request.get_json(silent=True) or request.form
    kw = (d.get("keyword") or "").strip()
    ptype = d.get("pan_type")
    if not kw:
        return jsonify({"ok": False, "error": "请输入片名"}), 400
    shares = KPAN.search_pan_shares(kw, ptype)
    return jsonify({"ok": True, "shares": shares})


# ---------------- 点115 (m.dian115.com / MADREEL) 影视资源库管理 ----------------

@app.route("/api/admin/dian115/status", methods=["GET"])
@_admin_required
def api_admin_dian115_status():
    """获取当前已配置的点115账号状态"""
    acc = KD115.get_dian115_account()
    return jsonify({"ok": True, "account": acc})


@app.route("/api/admin/dian115/save", methods=["POST"])
@_admin_required
def api_admin_dian115_save():
    """保存并验证点115账号 Cookie (自动 ECDSA P-256 安全握手)"""
    d = request.get_json(silent=True) or request.form
    cookie = (d.get("cookie") or "").strip()
    if not cookie:
        return jsonify({"ok": False, "error": "Cookie 或 Token 不能为空"}), 400
    res = KD115.save_dian115_cookie(cookie)
    return jsonify(res)


@app.route("/api/admin/dian115/delete", methods=["POST", "DELETE"])
@_admin_required
def api_admin_dian115_delete():
    """解绑/断开点115账号"""
    KD115.delete_dian115_account()
    return jsonify({"ok": True, "message": "点115账号已成功解绑"})


@app.route("/api/admin/dian115/search", methods=["GET", "POST"])
@_admin_required
def api_admin_dian115_search():
    """后台测试点115片名检索与 115 分享链接提取"""
    if request.method == "POST":
        d = request.get_json(silent=True) or request.form
        q = (d.get("query") or d.get("q") or "").strip()
    else:
        q = (request.args.get("query") or request.args.get("q") or "").strip()
    if not q:
        return jsonify({"ok": False, "error": "搜索片名不能为空"}), 400
    res = KD115.search_dian115_for_movie(q)
    return jsonify({"ok": True, "query": q, "results": res})


# ---------------- 夸克/UC 4K 影视资源库 (玩偶哥哥 / WoGG 聚合) 管理 ----------------

@app.route("/api/admin/quark_hub/status", methods=["GET"])
@_admin_required
def api_admin_quark_hub_status():
    """获取当前夸克 4K 资源库配置与健康状态"""
    cfg = KQ.get_quark_hub_config()
    return jsonify({"ok": True, "config": cfg})


@app.route("/api/admin/quark_hub/save", methods=["POST"])
@_admin_required
def api_admin_quark_hub_save():
    """保存并测试夸克影视站配置"""
    d = request.get_json(silent=True) or request.form
    site_url = (d.get("site_url") or "").strip()
    auto_sync = int(d.get("auto_sync", 1))
    res = KQ.save_quark_hub_config(site_url=site_url, auto_sync=auto_sync)
    return jsonify(res)


@app.route("/api/admin/quark_hub/search", methods=["GET", "POST"])
@_admin_required
def api_admin_quark_hub_search():
    """后台测试夸克 4K 片名检索与分享提取"""
    if request.method == "POST":
        d = request.get_json(silent=True) or request.form
        q = (d.get("query") or d.get("q") or "").strip()
    else:
        q = (request.args.get("query") or request.args.get("q") or "").strip()
    if not q:
        return jsonify({"ok": False, "error": "搜索片名不能为空"}), 400
    res = KQ.search_quark_shares_for_movie(q)
    return jsonify({"ok": True, "query": q, "results": res})


HOME_FEED_TTL = 600  # 首页片单与上游 kanju 同步间隔（10 分钟）
_HOME_FEED_LOCK = threading.Lock()
_HOME_FEED_REFRESHING = False


def _refresh_home_feed_sync(timeout=8):
    """从上游拉取最新首页全量栏目，清洗广告并原子写入 cache/home.json"""
    cache_file = os.path.join(CACHE_DIR, "home.json")
    try:
        st, r = up_req("GET", "/v1/feed/home?scope=public&mode=preview&sections=15&cards=12", timeout=timeout)
        if st == 200 and isinstance(r, dict) and r.get("sections") and len(r["sections"]) >= 8:
            clean_experience_ads(r)
            r["next_cursor"] = None
            if "meta" in r and isinstance(r["meta"], dict):
                r["meta"]["next_cursor"] = None
            tmp = cache_file + ".tmp"
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(r, f, ensure_ascii=False)
            os.replace(tmp, cache_file)
            print(f"[HomeSync] 已同步上游最新首页片单（{len(r['sections'])} 个栏目）", flush=True)
            return r
    except Exception as e:
        print(f"[HomeSync] 同步上游首页失败: {e}", flush=True)
    return None


def _trigger_home_feed_refresh():
    global _HOME_FEED_REFRESHING
    with _HOME_FEED_LOCK:
        if _HOME_FEED_REFRESHING:
            return
        _HOME_FEED_REFRESHING = True

    def _job():
        global _HOME_FEED_REFRESHING
        try:
            _refresh_home_feed_sync(timeout=10)
        finally:
            with _HOME_FEED_LOCK:
                _HOME_FEED_REFRESHING = False

    threading.Thread(target=_job, name="home-feed-sync", daemon=True).start()


def _start_home_feed_sync_daemon():
    def _loop():
        time.sleep(3)
        while True:
            _refresh_home_feed_sync(timeout=10)
            time.sleep(HOME_FEED_TTL)

    threading.Thread(target=_loop, name="home-feed-daemon", daemon=True).start()


KPAN.start_auto_purge_daemon()
KC.start_adult_prewarm_daemon()
_start_home_feed_sync_daemon()


if __name__ == "__main__":
    print("base:", pick_base())
    app.run(host="0.0.0.0", port=8077, threaded=True, debug=False)