# -*- coding: utf-8 -*-
"""
HGhub-Plugin (HPP 1.0) 原生 Python 适配模块
支持将成人短剧源无缝接入剧场8「午夜剧场 → 片源」与 TV 端：
  - hpp://chengguo : 橙果短剧 (chengguodj.com) — AES-CBC + SHA256/MD5 签名接口，HLS 直连
  - hpp://huangguo : 黄果短剧 (huangguoai.com) — JSON API + AES-CBC 封面透明解密代理 + HLS 直连
"""
import base64
import hashlib
import json
import re
import time
import urllib.parse

import requests
from cryptography.hazmat.primitives import padding as _sym_pad
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

_SESS = requests.Session()
_SESS.headers.update({"User-Agent": UA})


def is_hpp_url(api_url):
    return str(api_url or "").strip().lower().startswith("hpp://")


def hpp_kind(api_url):
    u = str(api_url or "").strip().lower()
    if not u.startswith("hpp://"):
        return ""
    return u[6:].split("/")[0].split("?")[0].strip()


# ==============================================================================
# 1. 橙果短剧 (chengguodj.com / api2.chengguodj.com)
# ==============================================================================
_CG_SITE = "https://chengguodj.com"
_CG_API = "https://api2.chengguodj.com"
_CG_PLAIN_PIC = "imgpublic.ycomesc.live"
_CG_KEY = b"2acf7e91e9864673"
_CG_IV = b"1c29882d3ddfcfd6"
_CG_SIGN_KEY = "5589d41f92a597d016b037ac37db243d"
_CG_CRYPT_PIC_RE = re.compile(r"(?:^https?://pic\.|gyezbp\.cn|mmgbaa\.cn|chengguopic\.|cglive\.)", re.I)

_CG_CATS = [
    {"type_id": "all", "type_name": "热播榜"},
    {"type_id": "yuanchuang", "type_name": "橙果原创"},
    {"type_id": "aiduanju", "type_name": "AI短剧"},
    {"type_id": "zhenren", "type_name": "真人短剧"},
    {"type_id": "mogai", "type_name": "AI魔改"},
    {"type_id": "manju", "type_name": "AI漫剧"},
]


def _cg_aes_encode(obj):
    raw = json.dumps(obj or {}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    padder = _sym_pad.PKCS7(128).padder()
    padded = padder.update(raw) + padder.finalize()
    cipher = Cipher(algorithms.AES(_CG_KEY), modes.CBC(_CG_IV))
    enc = cipher.encryptor()
    ct = enc.update(padded) + enc.finalize()
    return base64.b64encode(ct).decode("ascii")


def _cg_aes_decode(text):
    raw = base64.b64decode(str(text or "").replace(" ", "+"))
    cipher = Cipher(algorithms.AES(_CG_KEY), modes.CBC(_CG_IV))
    dec = cipher.decryptor()
    padded = dec.update(raw) + dec.finalize()
    unpadder = _sym_pad.PKCS7(128).unpadder()
    plain = unpadder.update(padded) + unpadder.finalize()
    return plain.decode("utf-8")


def _cg_sign(fields):
    parts = []
    for k in sorted(fields.keys()):
        if k in ("sign", "_ver") or fields[k] is None:
            continue
        v = str(fields[k])
        if k == "data":
            v = v.replace(" ", "+")
        parts.append(f"{k}={v}")
    sha = hashlib.sha256(("&".join(parts) + _CG_SIGN_KEY).encode("utf-8")).hexdigest()
    return hashlib.md5(sha.encode("utf-8")).hexdigest()


def _cg_api_data(path, body=None, json_body=False, timeout=14):
    headers = {"Accept": "application/json", "Origin": _CG_SITE, "Referer": _CG_SITE + "/", "User-Agent": UA}
    if json_body:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body or {}).encode("utf-8")
    else:
        fields = {
            "_ver": "v0",
            "data": _cg_aes_encode(body or {}),
            "timestamp": int(time.time()),
            "client": "ios",
        }
        fields["sign"] = _cg_sign(fields)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        payload = urllib.parse.urlencode([(k, fields[k]) for k in ("_ver", "client", "data", "sign", "timestamp")])
    r = _SESS.post(f"{_CG_API}{path}", data=payload, headers=headers, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    env = r.json()
    if not isinstance(env, dict) or not isinstance(env.get("data"), str):
        raise RuntimeError("返回格式异常")
    parsed = json.loads(_cg_aes_decode(env["data"]))
    if not isinstance(parsed, dict) or parsed.get("success") is False:
        err = (parsed.get("error") or {}).get("message") if isinstance(parsed, dict) else "接口失败"
        raise RuntimeError(err or "接口失败")
    return parsed.get("data") or {}


def _cg_plain_pic(url):
    u = str(url or "").strip()
    if not u.startswith("http"):
        return ""
    if _CG_CRYPT_PIC_RE.search(u):
        return re.sub(r"^https?://[^/]+", f"https://{_CG_PLAIN_PIC}", u, flags=re.I)
    return u


def _cg_cover(row):
    cov = row.get("cover")
    u = cov if isinstance(cov, str) else ((cov or {}).get("url") or "")
    fb = row.get("cover_fallback_url") if isinstance(cov, str) else ((cov or {}).get("fallback_url") or "")
    p = _cg_plain_pic(u)
    if p:
        return p
    fb = str(fb or "").strip()
    if fb.startswith("http"):
        return fb
    if fb:
        return f"{_CG_SITE}/{fb.lstrip('/')}"
    return ""


def _cg_map_item(row):
    slug = str(row.get("slug") or "").strip()
    title = str(row.get("title") or "").strip()
    if not slug or not title:
        return None
    ch = row.get("channel") or row.get("line") or {}
    tname = str(ch.get("name") or "成人短剧").strip() if isinstance(ch, dict) else "成人短剧"
    pub = int(row.get("published_episode_count") or row.get("total_episode_count") or 1)
    remarks = f"更新至{pub}集" if pub > 1 else "全集"
    return {
        "vod_id": slug,
        "title": title,
        "poster": _cg_cover(row),
        "remarks": remarks,
        "type_name": tname,
        "year": "",
        "area": "短剧",
        "actor": "",
        "blurb": str(row.get("intro") or "").strip()[:500],
        "episode_count": max(1, pub),
    }


def _cg_browse(type_id="", q="", page=1, timeout=14):
    pg = max(1, int(page or 1))
    if q:
        path = f"/api/v1/search?q={urllib.parse.quote(q)}&page={pg}"
    elif type_id and type_id != "all":
        path = f"/api/v1/channels/{urllib.parse.quote(type_id)}?page={pg}"
    else:
        path = f"/api/v1/dramas?page={pg}"
    data = _cg_api_data(path, {}, json_body=False, timeout=timeout)
    rows = data.get("items") or data.get("dramas") or []
    items = []
    seen = set()
    for row in rows:
        it = _cg_map_item(row)
        if not it or it["vod_id"] in seen:
            continue
        seen.add(it["vod_id"])
        items.append(it)
    pag = data.get("pagination") or {}
    total_pages = int(pag.get("total_pages") or (pg + 1 if pag.get("dramas_has_more") else pg))
    total = int(pag.get("total") or pag.get("total_items") or (total_pages * max(len(items), 20)))
    return {
        "ok": True,
        "categories": _CG_CATS,
        "active_type_id": type_id or "all",
        "items": items,
        "page": pg,
        "pagecount": max(1, total_pages),
        "total": max(len(items), total),
    }


def _cg_detail(slug, timeout=14):
    data = _cg_api_data(f"/api/v1/dramas/{urllib.parse.quote(str(slug))}", {}, json_body=False, timeout=timeout)
    base = _cg_map_item({**data, "slug": data.get("slug") or slug})
    if not base:
        return None
    eps = []
    for row in (data.get("episodes") or []):
        num = row.get("number")
        try:
            n_i = int(num)
        except Exception:
            continue
        lbl = str(row.get("title") or f"第{n_i}集").strip()
        eps.append({
            "name": lbl,
            "url": f"hpp_play://chengguo/{urllib.parse.quote(str(slug), safe='')}/{n_i}",
        })
    if not eps:
        eps.append({"name": "第1集", "url": f"hpp_play://chengguo/{urllib.parse.quote(str(slug), safe='')}/1"})
    base["play_lines"] = [{"play_from": "chengguo", "episodes": eps}]
    return base


def _cg_resolve_play(slug, ep_num, timeout=15):
    path = f"/api/v1/dramas/{urllib.parse.quote(str(slug))}/episodes/{int(ep_num)}"
    last_err = None
    for _ in range(2):
        try:
            data = _cg_api_data(path, {}, json_body=True, timeout=timeout)
            media = data.get("media") or {}
            u = str(media.get("source_url") or "").strip()
            if u.startswith("http"):
                kind = "m3u8" if (str(media.get("format") or "").lower() == "hls" or ".m3u8" in u.lower()) else "mp4"
                return {"ok": True, "url": u, "url_kind": kind, "referer": _CG_SITE + "/"}
            last_err = "这一集暂无播放地址"
        except Exception as e:
            last_err = str(e)
    return {"ok": False, "error": last_err or "取流失败"}


# ==============================================================================
# 2. 黄果短剧 (huangguoai.com)
# ==============================================================================
_HG_SITE = "https://huangguoai.com"
_HG_IMG_KEY = b"f5d965df75336270"
_HG_IMG_IV = b"97b60394abc2fbe1"
_HG_IMG_HOSTS = {"pic.qnlycc.cn", "pic.drleao.cn", "pic.eanfog.cn", "pic.zdmhyg.cn", "pic.tuafjz.cn"}

_HG_CATS = [
    {"type_id": "all", "type_name": "最近更新"},
    {"type_id": "24", "type_name": "短剧"},
    {"type_id": "25", "type_name": "漫剧"},
    {"type_id": "26", "type_name": "AI换脸"},
    {"type_id": "27", "type_name": "AI魔改"},
    {"type_id": "rank:hot", "type_name": "热播榜"},
    {"type_id": "rank:recommend", "type_name": "推荐榜"},
    {"type_id": "rank:potential", "type_name": "潜力榜"},
]


def _hg_headers():
    return {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": UA,
        "Referer": _HG_SITE + "/",
        "Origin": _HG_SITE,
    }


def _hg_api(path, method="GET", params=None, json_body=None, timeout=12):
    r = _SESS.request(
        method,
        f"{_HG_SITE}{path}",
        params=params,
        json=json_body,
        headers=_hg_headers(),
        timeout=timeout,
    )
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    body = r.json()
    if not isinstance(body, dict) or body.get("status") != 1:
        raise RuntimeError(str((body or {}).get("msg") or "接口返回失败"))
    return body.get("data")


def _hg_strip_auth_key(url):
    u = str(url or "").strip()
    if "auth_key=" not in u or "?" not in u:
        return u
    head, qs = u.split("?", 1)
    kept = [kv for kv in qs.split("&") if kv and not kv.startswith("auth_key=")]
    return f"{head}?{'&'.join(kept)}" if kept else head


def _hg_cover_proxy(url):
    u = str(url or "").strip()
    if not u.startswith("http"):
        return ""
    host = urllib.parse.urlparse(u).hostname or ""
    if host.lower().startswith("pic.") or host.lower() in _HG_IMG_HOSTS:
        clean_u = _hg_strip_auth_key(u)
        return f"/api/midnight/img?k=huangguo&u={urllib.parse.quote(clean_u, safe='')}"
    return u


def decrypt_huangguo_image(raw_bytes):
    """解密黄果短剧 AES-128-CBC 无填充加密封面（自动识别已明文图片直接透传）"""
    if not raw_bytes:
        return b"", "image/jpeg"
    if raw_bytes[:3] == b"\xff\xd8\xff":
        return raw_bytes, "image/jpeg"
    if raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        return raw_bytes, "image/png"
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return raw_bytes, "image/webp"
    # AES-CBC 无填充：按 16 字节对齐解密
    n = (len(raw_bytes) // 16) * 16
    if n < 16:
        return raw_bytes, "image/jpeg"
    cipher = Cipher(algorithms.AES(_HG_IMG_KEY), modes.CBC(_HG_IMG_IV))
    dec = cipher.decryptor()
    plain = dec.update(raw_bytes[:n]) + dec.finalize()
    if n < len(raw_bytes):
        plain += raw_bytes[n:]
    ctype = "image/jpeg"
    if plain[:8] == b"\x89PNG\r\n\x1a\n":
        ctype = "image/png"
    elif plain[:4] == b"RIFF" and plain[8:12] == b"WEBP":
        ctype = "image/webp"
    elif plain[:3] == b"GIF":
        ctype = "image/gif"
    return plain, ctype


def _hg_map_item(row):
    if not isinstance(row, dict):
        return None
    raw_id = row.get("id") if row.get("id") is not None else row.get("video_id")
    vid = str(raw_id or "").strip()
    title = str(row.get("title") or "").strip()
    if not vid or not title:
        return None
    ep_cnt = int(row.get("episode_count") or row.get("total_episodes") or 1)
    remarks = f"全{ep_cnt}集" if row.get("is_finished") and ep_cnt > 1 else (f"更新至{ep_cnt}集" if ep_cnt > 1 else "短剧")
    return {
        "vod_id": vid,
        "title": title,
        "poster": _hg_cover_proxy(row.get("cover") or ""),
        "remarks": remarks,
        "type_name": str(row.get("category_name") or row.get("cate_name") or "黄果短剧").strip(),
        "year": "",
        "area": "短剧",
        "actor": "",
        "blurb": str(row.get("description") or "").strip()[:500],
        "episode_count": max(1, ep_cnt),
    }


def _hg_browse(type_id="", q="", page=1, timeout=12):
    pg = max(1, int(page or 1))
    tid = str(type_id or "all").strip()
    if q:
        data = _hg_api("/api/search", params={"q": q, "page": pg, "size": 24}, timeout=timeout)
        rows = data if isinstance(data, list) else ((data or {}).get("items") or (data or {}).get("list") or [])
        # 单字或冷门词向量搜索为空时，回退常规列表按标题模糊过滤
        if not rows and pg == 1:
            try:
                fb = _hg_api("/api/videos", params={"page": 1, "size": 50}, timeout=timeout)
                fb_rows = fb if isinstance(fb, list) else ((fb or {}).get("items") or [])
                rows = [r for r in fb_rows if q.lower() in str((r or {}).get("title") or "").lower()]
                data = {"items": rows, "pagination": {"total": len(rows), "pages": 1}}
            except Exception:
                pass
    elif tid.startswith("rank:"):
        data = _hg_api(f"/api/ranks/{urllib.parse.quote(tid[5:])}", timeout=timeout)
    else:
        params = {"page": pg, "size": 24}
        if tid.isdigit():
            params["cate_id"] = tid
        data = _hg_api("/api/videos", params=params, timeout=timeout)
    rows = data if isinstance(data, list) else ((data or {}).get("items") or (data or {}).get("list") or [])
    items = []
    seen = set()
    for row in rows:
        it = _hg_map_item(row)
        if not it or it["vod_id"] in seen:
            continue
        seen.add(it["vod_id"])
        items.append(it)
    pag = (data.get("pagination") or {}) if isinstance(data, dict) else {}
    total = int(pag.get("total") or len(items))
    pages = int(pag.get("pages") or max(1, (total + 23) // 24))
    return {
        "ok": True,
        "categories": _HG_CATS,
        "active_type_id": tid,
        "items": items,
        "page": pg,
        "pagecount": max(1, pages),
        "total": max(len(items), total),
    }


def _hg_detail(vid, timeout=12):
    data = _hg_api(f"/api/videos/{urllib.parse.quote(str(vid))}", timeout=timeout)
    if not isinstance(data, dict):
        return None
    base = _hg_map_item({**data, "id": data.get("id") if data.get("id") is not None else vid})
    if not base:
        return None
    eps = []
    raw_eps = data.get("episodes") if isinstance(data.get("episodes"), list) else []
    for idx, row in enumerate(raw_eps, 1):
        if isinstance(row, dict):
            num = int(row.get("episode_number") or row.get("number") or row.get("ep") or idx)
            lbl = str(row.get("title") or f"第{num}集").strip()
        else:
            num = idx
            lbl = f"第{num}集"
        eps.append({"name": lbl, "url": f"hpp_play://huangguo/{urllib.parse.quote(str(vid), safe='')}/{num}"})
    if not eps:
        cnt = max(1, int(data.get("episode_count") or data.get("total_episodes") or 1))
        for n in range(1, cnt + 1):
            eps.append({"name": f"第{n}集", "url": f"hpp_play://huangguo/{urllib.parse.quote(str(vid), safe='')}/{n}"})
    base["play_lines"] = [{"play_from": "huangguo", "episodes": eps}]
    return base


def _hg_resolve_play(vid, ep_num, timeout=15):
    try:
        data = _hg_api(
            f"/api/videos/{urllib.parse.quote(str(vid))}/episodes/{int(ep_num)}/playback",
            method="POST",
            json_body={},
            timeout=timeout,
        )
        streams = (data or {}).get("streams") if isinstance(data, dict) else {}
        if isinstance(streams, dict):
            for k in ("main", "hevc", "preview"):
                u = str(streams.get(k) or "").strip()
                if u.startswith("http"):
                    kind = "m3u8" if ".m3u8" in u.lower() else "mp4"
                    return {"ok": True, "url": u, "url_kind": kind, "referer": _HG_SITE + "/"}
        return {"ok": False, "error": "该集暂无可用播放地址"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ==============================================================================
# 3. 18PORNY 短剧集库 (lovebox.xm0108.lol / www.18porny.cloud)
# ==============================================================================
_LB_BASES = ["https://lovebox.xm0108.lol", "https://www.18porny.cloud"]
_LB_CATS = [
    {"type_id": "series", "type_name": "短剧集"},
    {"type_id": "aiduanju", "type_name": "AI短剧"},
    {"type_id": "guochanchuanmei", "type_name": "国产传媒"},
    {"type_id": "guochan", "type_name": "国产专区"},
    {"type_id": "zhongwenjuqing", "type_name": "中文剧情"},
    {"type_id": "juqinglunli", "type_name": "剧情伦理"},
    {"type_id": "rihan", "type_name": "日韩专区"},
    {"type_id": "zhongwenzimu", "type_name": "中文字幕"},
    {"type_id": "dongman", "type_name": "动漫专区"},
    {"type_id": "oumeihaiwai", "type_name": "欧美海外"},
]
_LB_PAGE_CACHE = {}


def _lb_fetch(path, timeout=14):
    last_err = "站点不可达"
    for base in _LB_BASES:
        url = path if path.startswith("http") else f"{base}{path}"
        try:
            r = _SESS.get(
                url,
                headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml", "Referer": base + "/"},
                timeout=timeout,
                allow_redirects=True,
                verify=False,
            )
            if r.status_code == 200 and r.text:
                return r.text, r.url, base
            last_err = f"HTTP {r.status_code}"
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(last_err)


def _lb_extract_player_aaaa(html):
    at = html.find("player_aaaa")
    if at < 0:
        return None
    start = html.find("{", at)
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(html)):
        c = html[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[start:i + 1])
                except Exception:
                    return None
    return None


def _lb_parse_cards(html, base):
    import html as _html
    # 截取主结果区域，避免把空结果页下方的“大家正在看”误当搜索命中
    scope = html
    m_grid = re.search(r'<div[^>]+class="[^"]*(?:ys2-results-grid|ys2-series-grid)[^"]*"[^>]*>(.*?)</section>', html, re.S | re.I)
    if m_grid:
        scope = m_grid.group(1)
    items = []
    seen = set()
    for m_art in re.finditer(r"<article\b[^>]*>(.*?)</article>", scope, re.S | re.I):
        blk = m_art.group(1)
        m_id = re.search(r'href="[^"]*/vod/(?:play|detail)/id/(\d+)', blk, re.I)
        if not m_id:
            continue
        vid = m_id.group(1)
        if vid in seen:
            continue
        title = ""
        m_t = re.search(r'title="([^"]+)"', blk)
        if m_t:
            title = _html.unescape(m_t.group(1)).strip()
        if not title:
            m_h = re.search(r"<h[23][^>]*>(.*?)</h[23]>", blk, re.S | re.I)
            if m_h:
                title = _html.unescape(re.sub(r"<[^>]+>", "", m_h.group(1))).strip()
        title = re.sub(r"^《|》$", "", title).strip()
        if not title:
            continue
        poster = ""
        m_img = re.search(r'<img[^>]+(?:data-src|src)="([^"]+)"', blk, re.I)
        if m_img:
            p = m_img.group(1).strip()
            if p.startswith("//"):
                poster = "https:" + p
            elif p.startswith("/") and not p.startswith(("/template/", "/static/")):
                poster = base + p
            elif p.startswith("http"):
                poster = p
        remarks = ""
        m_b = re.search(r'class="[^"]*(?:ys2-series-episodes|ys2-card-duration)[^"]*"[^>]*>(.*?)<', blk, re.S | re.I)
        if m_b:
            remarks = _html.unescape(re.sub(r"\s+", "", m_b.group(1))).strip()[:20]
        seen.add(vid)
        items.append({
            "vod_id": vid,
            "title": title[:200],
            "poster": poster,
            "remarks": remarks or "短剧",
            "type_name": "18PORNY短剧",
            "year": "",
            "area": "短剧",
            "actor": "",
            "blurb": "",
        })
    return items


def _lb_browse(type_id="", q="", page=1, timeout=14):
    pg = max(1, int(page or 1))
    tid = str(type_id or "series").strip().lower()
    if q:
        path = f"/vod/search/by/time/page/{pg}/wd/{urllib.parse.quote(q)}.html"
    elif tid == "series":
        path = f"/topic/index.html?by=time&page={pg}"
    else:
        path = f"/vod/show/id/{urllib.parse.quote(tid)}/page/{pg}.html" if pg > 1 else f"/vod/type/id/{urllib.parse.quote(tid)}.html"
    html_text, _, base = _lb_fetch(path, timeout=timeout)
    items = _lb_parse_cards(html_text, base)
    has_more = len(items) >= 12
    pagecount = pg + 1 if has_more else pg
    return {
        "ok": True,
        "categories": _LB_CATS,
        "active_type_id": tid,
        "items": items,
        "page": pg,
        "pagecount": pagecount,
        "total": max(len(items), pagecount * max(len(items), 16)),
    }


def _lb_detail(vid, timeout=14):
    import html as _html
    html_text, final_url, base = _lb_fetch(f"/vod/detail/id/{urllib.parse.quote(str(vid))}.html", timeout=timeout)
    if not re.search(rf"/vod/(?:detail|play)/id/{re.escape(str(vid))}(?:[./])", final_url):
        return None
    title = ""
    m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html_text, re.S | re.I)
    if m_h1:
        title = _html.unescape(re.sub(r"<[^>]+>", "", m_h1.group(1))).strip()
    if not title:
        m_t = re.search(r"<title>(.*?)</title>", html_text, re.S | re.I)
        if m_t:
            title = _html.unescape(m_t.group(1)).split("-")[0].strip()
    title = re.sub(r"^《|》$", "", title).strip() or str(vid)
    poster = ""
    m_p = re.search(r'data-poster="([^"]+)"', html_text, re.I) or re.search(r'class="[^"]*ys2-series-media[^"]*"[\s\S]*?<img[^>]+src="([^"]+)"', html_text, re.I)
    if m_p:
        p = m_p.group(1).strip()
        poster = ("https:" + p) if p.startswith("//") else ((base + p) if p.startswith("/") else p)

    eps = []
    seen_nid = set()
    m_list = re.search(r'class="[^"]*ys2-series-episode-list[^"]*"[^>]*>([\s\S]*?)</div>', html_text, re.I)
    if m_list:
        for m_ep in re.finditer(r'href="([^"]*/vod/play/id/\d+/sid/(\d+)/nid/(\d+)\.html)"[^>]*>(.*?)</a>', m_list.group(1), re.S | re.I):
            sid_n, nid_n = int(m_ep.group(2)), int(m_ep.group(3))
            if nid_n in seen_nid:
                continue
            seen_nid.add(nid_n)
            lbl = _html.unescape(re.sub(r"<[^>]+>", "", m_ep.group(4))).strip() or f"第{nid_n}集"
            eps.append((nid_n, {"name": lbl[:40], "url": f"hpp_play://lovebox/{vid}/{nid_n}"}))
        eps.sort(key=lambda x: x[0])
        eps = [x[1] for x in eps]

    if not eps:
        _LB_PAGE_CACHE[f"{vid}:1"] = (time.time(), html_text, base)
        eps = [{"name": "正片", "url": f"hpp_play://lovebox/{vid}/1"}]

    return {
        "vod_id": str(vid),
        "title": title,
        "poster": poster,
        "remarks": f"共{len(eps)}集" if len(eps) > 1 else "正片",
        "type_name": "18PORNY短剧",
        "year": "",
        "area": "短剧",
        "actor": "",
        "blurb": "",
        "play_lines": [{"play_from": "lovebox", "episodes": eps}],
    }


def _lb_resolve_play(vid, ep_num, timeout=15):
    try:
        key = f"{vid}:{int(ep_num)}"
        cached = _LB_PAGE_CACHE.get(key)
        if cached and (time.time() - cached[0]) < 120:
            html_text, base = cached[1], cached[2]
        else:
            html_text, final_url, base = _lb_fetch(f"/vod/play/id/{urllib.parse.quote(str(vid))}/sid/1/nid/{int(ep_num)}.html", timeout=timeout)
            if not re.search(rf"/vod/play/id/{re.escape(str(vid))}/sid/\d+/nid/{int(ep_num)}\.html", final_url):
                return {"ok": False, "error": "该集不存在或已下架"}
            _LB_PAGE_CACHE[key] = (time.time(), html_text, base)
        u = ""
        cfg = _lb_extract_player_aaaa(html_text)
        if cfg:
            u = str(cfg.get("url") or "").replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/").replace("&amp;", "&").strip()
        if not u.startswith("http"):
            # 兼容 Nuxt SSR payload 中以 \u002F 转义的 m3u8 播放地址
            unesc = html_text.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/").replace("&amp;", "&")
            m_u = re.search(r'(https?://[^\s"\'<>\\]+?\.m3u8[^\s"\'<>\\]*)', unesc, re.I)
            if m_u:
                u = m_u.group(1).strip()
        if not u.startswith("http"):
            return {"ok": False, "error": "该集暂无可用播放地址"}
        kind = "m3u8" if ".m3u8" in u.lower() else "mp4"
        return {"ok": True, "url": u, "url_kind": kind, "referer": base + "/"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ==============================================================================
# 统一调度入口
# ==============================================================================
def get_categories(api_url):
    k = hpp_kind(api_url)
    if k == "chengguo":
        return list(_CG_CATS)
    if k == "huangguo":
        return list(_HG_CATS)
    if k == "lovebox":
        return list(_LB_CATS)
    return []


def browse(api_url, type_id="", q="", page=1, timeout=14):
    k = hpp_kind(api_url)
    try:
        if k == "chengguo":
            return _cg_browse(type_id=type_id, q=q, page=page, timeout=timeout)
        if k == "huangguo":
            return _hg_browse(type_id=type_id, q=q, page=page, timeout=timeout)
        if k == "lovebox":
            return _lb_browse(type_id=type_id, q=q, page=page, timeout=timeout)
        return {"ok": False, "error": f"不支持的 HPP 源: {k}"}
    except Exception as e:
        return {"ok": False, "error": str(e), "categories": get_categories(api_url)}


def get_detail(api_url, vod_id, timeout=14):
    k = hpp_kind(api_url)
    try:
        if k == "chengguo":
            return _cg_detail(vod_id, timeout=timeout)
        if k == "huangguo":
            return _hg_detail(vod_id, timeout=timeout)
        if k == "lovebox":
            return _lb_detail(vod_id, timeout=timeout)
    except Exception:
        return None
    return None


def resolve_play_url(hpp_play_url, timeout=15):
    """解析 hpp_play://<kind>/<vod_id>/<ep_num> -> {"ok": True, "url": "https://...", "url_kind": "m3u8", "referer": "..."}"""
    u = str(hpp_play_url or "").strip()
    if not u.startswith("hpp_play://"):
        return {"ok": False, "error": "非 HPP 播放地址"}
    parts = u[len("hpp_play://"):].split("/")
    if len(parts) < 3:
        return {"ok": False, "error": "HPP 播放地址格式错误"}
    kind = parts[0].lower()
    vod_id = urllib.parse.unquote(parts[1])
    try:
        ep_num = int(parts[2])
    except Exception:
        ep_num = 1
    if kind == "chengguo":
        return _cg_resolve_play(vod_id, ep_num, timeout=timeout)
    if kind == "huangguo":
        return _hg_resolve_play(vod_id, ep_num, timeout=timeout)
    if kind == "lovebox":
        return _lb_resolve_play(vod_id, ep_num, timeout=timeout)
    return {"ok": False, "error": f"未知 HPP 类型: {kind}"}
