#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看剧AI 复刻站 —— 本地多源采集调度引擎 (MacCMS v10 + 4K/蓝光专区)
支持：
1. 苹果CMS v10 JSON API 采集标准 (ac=detail, ac=list)
2. 内置 4K/蓝光 高清采集源 + 极速 1080P 源
3. 并发搜索聚合、标题与剧集智能去重、测速与按画质权重排序
4. 4K 播放线路本地防重限流缓存 (TTL 2小时)
5. 自定义私有频道与分类映射绑定 (SQLite 存储)
"""

import os
import re
import time
import json
import hashlib
import sqlite3
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "juchang8.db") if (
    os.path.exists(os.path.join(HERE, "juchang8.db")) or not os.path.exists(os.path.join(HERE, "kanju.db"))
) else os.path.join(HERE, "kanju.db")

# 默认内置优质采集源列表 (涵盖 4K 专区、蓝光专区、极速 1080P)
DEFAULT_SOURCES = [
    {
        "key": "tiankong_4k",
        "name": "天空4K资源",
        "api_url": "https://maccms.tiankongapi.com/api.php/provide/vod/",
        "api_type": "maccms_json",
        "is_4k": 1,
        "is_enabled": 1,
        "is_custom": 0,
        "weight": 100,
        "category_mapping": "{}"
    },
    {
        "key": "liangzi_4k",
        "name": "量子4K资源",
        "api_url": "https://cj.lziapi.com/api.php/provide/vod/",
        "api_type": "maccms_json",
        "is_4k": 1,
        "is_enabled": 1,
        "is_custom": 0,
        "weight": 95,
        "category_mapping": "{}"
    },
    {
        "key": "feifan_4k",
        "name": "非凡4K高清",
        "api_url": "https://cj.ffzyapi.com/api.php/provide/vod/",
        "api_type": "maccms_json",
        "is_4k": 1,
        "is_enabled": 1,
        "is_custom": 0,
        "weight": 90,
        "category_mapping": "{}"
    },
    {
        "key": "baofeng_4k",
        "name": "暴风4K蓝光",
        "api_url": "https://bfzyapi.com/api.php/provide/vod/",
        "api_type": "maccms_json",
        "is_4k": 1,
        "is_enabled": 1,
        "is_custom": 0,
        "weight": 85,
        "category_mapping": "{}"
    },
    {
        "key": "hongniu",
        "name": "红牛极速源",
        "api_url": "https://www.hongniuzy2.com/api.php/provide/vod/",
        "api_type": "maccms_json",
        "is_4k": 0,
        "is_enabled": 1,
        "is_custom": 0,
        "weight": 80,
        "category_mapping": "{}"
    },
    {
        "key": "jisu",
        "name": "极速快线源",
        "api_url": "https://jszyapi.com/api.php/provide/vod/",
        "api_type": "maccms_json",
        "is_4k": 0,
        "is_enabled": 1,
        "is_custom": 0,
        "weight": 75,
        "category_mapping": "{}"
    },
    {
        "key": "suoni",
        "name": "索尼高清源",
        "api_url": "https://suoniapi.com/api.php/provide/vod/",
        "api_type": "maccms_json",
        "is_4k": 0,
        "is_enabled": 1,
        "is_custom": 0,
        "weight": 70,
        "category_mapping": "{}"
    }
]

# 本地解析缓存 (内存字典 + TTL)
_RESOLVE_CACHE = {}  # {cache_key: {"data": {...}, "expire_at": int}}
_ADULT_VOD_CACHE = {}  # {vid: {"item": ..., "expire_at": ...}}


def _fetch_maccms_page(source, wd="", page=1, ids=None, timeout=5):
    """通用 MacCMS v10 JSON 查询（支持关键词 wd / 分页 pg / 指定 ids）"""
    api_url = (source.get("api_url") or "").strip()
    if not api_url or api_url.lower().startswith("hpp://"):
        return []
    sep = "&" if "?" in api_url else "?"
    if ids is not None:
        url = f"{api_url}{sep}ac=detail&ids={urllib.parse.quote(str(ids))}"
    elif wd:
        url = f"{api_url}{sep}ac=detail&wd={urllib.parse.quote(wd)}&pg={page}"
    else:
        url = f"{api_url}{sep}ac=detail&pg={page}"
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0"}, timeout=timeout)
        if r.status_code != 200:
            return []
        data = r.json()
        raw_list = data.get("list") or []
        out = []
        for it in raw_list:
            play_lines = parse_maccms_play_url(it.get("vod_play_url") or "", it.get("vod_play_from") or "")
            if not play_lines:
                continue
            out.append({
                "source_id": source["id"],
                "source_name": source["name"],
                "source_key": source["key"],
                "is_4k": int(source.get("is_4k") or 0),
                "vod_id": str(it.get("vod_id") or ""),
                "vod_name": (it.get("vod_name") or "").strip(),
                "vod_pic": (it.get("vod_pic") or "").strip(),
                "vod_actor": (it.get("vod_actor") or "").strip(),
                "vod_director": (it.get("vod_director") or "").strip(),
                "vod_year": (it.get("vod_year") or "").strip(),
                "vod_area": (it.get("vod_area") or "").strip(),
                "vod_remarks": (it.get("vod_remarks") or "").strip(),
                "vod_content": (it.get("vod_content") or it.get("vod_blurb") or "").strip(),
                "type_name": (it.get("type_name") or "").strip(),
                "play_lines": play_lines,
            })
        return out
    except Exception:
        return []


def browse_adult_sources(q="", page=1, limit=20, timeout=5):
    """在所有已启用的午夜剧场成人源 (is_adult=1) 中搜索或浏览影片，返回兼容 /v1/browse/catalog 的 cards 列表"""
    sources = list_sources(include_disabled=False, adult_only=True)
    if not sources:
        return []
    q = (q or "").strip()
    now = int(time.time())
    all_items = []
    with ThreadPoolExecutor(max_workers=min(len(sources), 6)) as ex:
        futs = [ex.submit(_fetch_maccms_page, s, q, page, None, timeout) for s in sources]
        for fut in as_completed(futs):
            try:
                res = fut.result()
                if res:
                    all_items.extend(res)
            except Exception:
                pass

    cards = []
    seen = set()
    for it in all_items:
        vid = f"col_adult_{it['source_id']}_{it['vod_id']}"
        if not it["vod_name"] or vid in seen:
            continue
        seen.add(vid)
        if len(_ADULT_VOD_CACHE) > 2000:
            _ADULT_VOD_CACHE.clear()
        _ADULT_VOD_CACHE[vid] = {"item": it, "expire_at": now + 7200}

        yr = None
        if it["vod_year"] and it["vod_year"].isdigit():
            yr = int(it["vod_year"])
        ep_cnt = max(1, max((len(pl.get("episodes") or []) for pl in it["play_lines"]), default=1))
        genres = ["18+"]
        if it["type_name"]:
            genres.append(it["type_name"])
        genres.append(it["source_name"])
        cards.append({
            "id": vid,
            "variant_id": vid,
            "work_id": f"aw_{vid}",
            "seasons": [],
            "title": it["vod_name"],
            "normalized_title": it["vod_name"],
            "aliases": [],
            "content_kind": "adult",
            "is_adult": True,
            "year": yr or 2025,
            "area": it["vod_area"] or "午夜专线",
            "genres": genres,
            "actors": [a.strip() for a in it["vod_actor"].split(",") if a.strip()][:5],
            "directors": [d.strip() for d in it["vod_director"].split(",") if d.strip()][:2],
            "poster_url": it["vod_pic"] or "/favicon.ico",
            "remarks": it["vod_remarks"] or f"更新至{ep_cnt}集",
            "overview": it["vod_content"][:300],
            "detail_url": f"/v1/catalog/{vid}",
            "has_playback": True,
            "episode_count": ep_cnt,
            "available_episode_count": ep_cnt,
            "playback_groups": [
                {"id": "m3u8", "label": it["source_name"], "type": "m3u8", "episode_count": ep_cnt, "episodes": []}
            ],
        })
        if len(cards) >= limit:
            break
    return cards


def get_adult_vod(vid):
    """根据 col_adult_<src_id>_<vod_id> 获取成人采集源影片详情与播放线路"""
    now = int(time.time())
    hit = _ADULT_VOD_CACHE.get(vid)
    if hit and hit["expire_at"] > now:
        return hit["item"]
    parts = str(vid or "").split("_")
    if len(parts) < 4 or parts[0] != "col" or parts[1] != "adult":
        return None
    try:
        src_id = int(parts[2])
        vod_id = "_".join(parts[3:])
    except Exception:
        return None
    src = next((s for s in list_sources(include_disabled=True) if s["id"] == src_id), None)
    if not src:
        return None
    if str(src.get("api_url") or "").strip().lower().startswith("hpp://"):
        import juchang8_hpp as HPP
        det = HPP.get_detail(src["api_url"], vod_id, timeout=14)
        if not det:
            return None
        item_obj = {
            "source_id": src["id"],
            "source_name": src["name"],
            "source_key": src["key"],
            "is_4k": int(src.get("is_4k") or 0),
            "vod_id": str(det.get("vod_id") or vod_id),
            "vod_name": det.get("title") or "",
            "vod_pic": det.get("poster") or "",
            "vod_actor": det.get("actor") or "",
            "vod_director": "",
            "vod_year": det.get("year") or "",
            "vod_area": det.get("area") or "短剧",
            "vod_remarks": det.get("remarks") or "",
            "vod_content": det.get("blurb") or "",
            "type_name": det.get("type_name") or src["name"],
            "play_lines": det.get("play_lines") or [],
            "is_hpp": True,
        }
        _ADULT_VOD_CACHE[vid] = {"item": item_obj, "expire_at": now + 3600}
        return item_obj
    items = _fetch_maccms_page(src, ids=vod_id, timeout=6)
    if not items:
        return None
    _ADULT_VOD_CACHE[vid] = {"item": items[0], "expire_at": now + 7200}
    return items[0]


_ADULT_CROSS_CACHE = {}
_CODE_RE = re.compile(r"\b(FC2[- ]?PPV[- ]?\d{5,8}|[A-Za-z]{2,6}-\d{2,6})\b", re.I)


def _extract_adult_match_key(title):
    """提取影片匹配键：优先提取标准番号（如 DAL-001 / FC2-PPV-123456），否则返回清洗后的片名核心词"""
    t = (title or "").strip()
    m = _CODE_RE.search(t)
    if m:
        code = re.sub(r"\s+", "-", m.group(1).upper())
        return code, True
    cleaned = re.sub(r"[\[\]【】()（）《》<>·•\-_!！?？:：,，。.\s]+", "", t)
    return cleaned[:16], False


def _titles_match_adult(base_title, cand_title, code_key, is_code):
    """判断两个成人源的影片是否为同一部"""
    if not cand_title:
        return False
    if is_code:
        cand_norm = re.sub(r"\s+", "-", cand_title.upper())
        # 严格匹配番号边界，避免 ABP-12 误匹配 ABP-123
        pat = re.escape(code_key) + r"(?!\d)"
        return bool(re.search(pat, cand_norm))
    a = re.sub(r"[\[\]【】()（）《》<>·•\-_!！?？:：,，。.\s]+", "", base_title or "").lower()
    b = re.sub(r"[\[\]【】()（）《》<>·•\-_!！?？:：,，。.\s]+", "", cand_title or "").lower()
    if not a or not b:
        return False
    if a == b or (len(a) >= 6 and (a in b or b in a)):
        return True
    set_a, set_b = set(a), set(b)
    overlap = len(set_a & set_b) / max(1, min(len(set_a), len(set_b)))
    return len(a) >= 6 and len(b) >= 6 and overlap >= 0.72


def _probe_stream_ttfb(url, timeout=2.5, strict_web=False):
    """轻量并发测速：探测 m3u8/mp4 真实首包响应时间（毫秒），严格校验 TLS/M3U8 内容与跨域头，不可达返回 99999"""
    t0 = time.time()
    try:
        r = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
                "Origin": "https://juchang8.com",
            },
            timeout=timeout,
            stream=True,
            verify=True if strict_web else False,
        )
        code = r.status_code
        acao = (r.headers.get("Access-Control-Allow-Origin") or "").strip()
        head = b""
        if 200 <= code < 400:
            for ch in r.iter_content(512):
                if ch:
                    head = ch[:512]
                    break
        r.close()
        if not (200 <= code < 400):
            return 99999
        if strict_web:
            if ".m3u8" in (url or "").lower() and b"#EXTM3U" not in head:
                return 99999
            if acao and acao != "*" and "juchang8.com" not in acao:
                return 99999
        return max(1, int((time.time() - t0) * 1000))
    except Exception:
        pass
    return 99999


def find_adult_cross_source_lines(primary_item, ep_idx=1, timeout=4.5):
    """跨成人源聚合同一部影片的全部可用线路，并实时并发测速按最快优先排序：
    - 返回列表每项含 source_id/source_name/source_key/play_from/url/url_kind/speed_ms/is_primary
    - 结果内存缓存 30 分钟，换源或重复打开 0ms 秒出
    """
    if not primary_item:
        return []
    vid_cache_key = f"{primary_item.get('source_id')}_{primary_item.get('vod_id')}_{ep_idx}"
    now = int(time.time())
    hit = _ADULT_CROSS_CACHE.get(vid_cache_key)
    if hit and hit["expire_at"] > now:
        return hit["lines"]

    candidates = []
    seen_urls = set()

    def _collect_from_item(it, is_primary=False):
        for pl in (it.get("play_lines") or []):
            eps = pl.get("episodes") or []
            if not eps:
                continue
            chosen = eps[min(max(0, ep_idx - 1), len(eps) - 1)]
            u_str = (chosen.get("url") or "").strip()
            ref_str = ""
            uk = ""
            if u_str.startswith("hpp_play://"):
                import juchang8_hpp as HPP
                resolved = HPP.resolve_play_url(u_str, timeout=15)
                if not resolved or not resolved.get("ok"):
                    continue
                u_str = (resolved.get("url") or "").strip()
                uk = resolved.get("url_kind") or "m3u8"
                ref_str = resolved.get("referer") or ""
            if not u_str or not u_str.startswith("http") or u_str in seen_urls:
                continue
            seen_urls.add(u_str)
            if not uk:
                uk = "m3u8" if ".m3u8" in u_str.lower() else ("mp4" if ".mp4" in u_str.lower() else "player")
            candidates.append({
                "source_id": it.get("source_id"),
                "source_name": it.get("source_name") or "成人源",
                "source_key": it.get("source_key") or "adult",
                "play_from": pl.get("play_from") or pl.get("from") or it.get("source_key") or "线路",
                "url": u_str,
                "url_kind": uk,
                "referer": ref_str,
                "is_primary": is_primary,
                "speed_ms": 99999,
            })

    _collect_from_item(primary_item, is_primary=True)

    # 并发去其他所有已启用的成人源中搜索同一部影片（按番号或片名精准匹配）
    title = (primary_item.get("vod_name") or "").strip()
    match_key, is_code = _extract_adult_match_key(title)
    other_sources = [
        s for s in list_sources(include_disabled=False, adult_only=True)
        if int(s["id"]) != int(primary_item.get("source_id") or -1)
    ]
    if match_key and other_sources:
        with ThreadPoolExecutor(max_workers=min(len(other_sources), 6)) as ex:
            futs = {ex.submit(_fetch_maccms_page, s, match_key, 1, None, timeout): s for s in other_sources}
            for fut in as_completed(futs):
                try:
                    rows = fut.result() or []
                    for r_it in rows:
                        if _titles_match_adult(title, r_it.get("vod_name") or "", match_key, is_code):
                            _collect_from_item(r_it, is_primary=False)
                            break  # 每个源取最匹配的一部即可，避免冗余
                except Exception:
                    pass

    # 若有多个候选线路，并发实时测速（2.5s 超时），严格按最快响应排序
    if len(candidates) > 1:
        with ThreadPoolExecutor(max_workers=min(len(candidates), 8)) as pool:
            fut_map = {pool.submit(_probe_stream_ttfb, c["url"], 2.5): c for c in candidates if c["url_kind"] in ("m3u8", "mp4")}
            for fut, c in fut_map.items():
                try:
                    c["speed_ms"] = fut.result()
                except Exception:
                    c["speed_ms"] = 99999
        candidates.sort(key=lambda c: (0 if c["url_kind"] == "m3u8" else (1 if c["url_kind"] == "mp4" else 2), c["speed_ms"], 0 if c["is_primary"] else 1))
    elif len(candidates) == 1 and candidates[0]["url_kind"] in ("m3u8", "mp4"):
        candidates[0]["speed_ms"] = _probe_stream_ttfb(candidates[0]["url"], 2.0)

    if len(_ADULT_CROSS_CACHE) > 1000:
        _ADULT_CROSS_CACHE.clear()
    ttl_cross = 240 if primary_item.get("is_hpp") else 1800
    _ADULT_CROSS_CACHE[vid_cache_key] = {"lines": candidates, "expire_at": now + ttl_cross}
    return candidates


_SRC_CAT_CACHE = {}
_ADULT_DISK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "adult_sources")


def _disk_cache_get(name, ttl=7200):
    try:
        fp = os.path.join(_ADULT_DISK_DIR, name)
        if os.path.exists(fp) and (time.time() - os.path.getmtime(fp)) < ttl:
            with open(fp, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return None


def _disk_cache_set(name, data):
    try:
        os.makedirs(_ADULT_DISK_DIR, exist_ok=True)
        fp = os.path.join(_ADULT_DISK_DIR, name)
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, fp)
    except Exception:
        pass


def _maccms_get_json(url, timeout=18):
    """带容错的 MacCMS JSON 请求：自动忽略证书异常、超时重试一次、https 失败自动尝试 http"""
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36"}
    urls = [url]
    if url.startswith("https://"):
        urls.append("http://" + url[8:])
    last_err = None
    for u in urls:
        for attempt in range(2):
            try:
                r = requests.get(u, headers=hdrs, timeout=timeout, verify=False)
                if r.status_code == 200:
                    return r.json(), None
                last_err = f"HTTP {r.status_code}"
            except Exception as e:
                last_err = type(e).__name__
            if attempt == 0:
                time.sleep(0.4)
    return None, last_err or "请求失败"


def get_source_categories(source_id, timeout=12, force_refresh=False):
    """获取指定 MacCMS 采集源的真实分类列表（磁盘持久化缓存 24 小时，解析一次即可秒开）"""
    now = int(time.time())
    disk_key = f"cats_{int(source_id)}.json"
    if not force_refresh:
        hit = _SRC_CAT_CACHE.get(source_id)
        if hit and hit["expire_at"] > now:
            return hit["cats"]
        disk_hit = _disk_cache_get(disk_key, ttl=86400)
        if isinstance(disk_hit, list) and disk_hit:
            _SRC_CAT_CACHE[source_id] = {"cats": disk_hit, "expire_at": now + 3600}
            return disk_hit
    src = next((s for s in list_sources(include_disabled=True) if s["id"] == int(source_id)), None)
    if not src or not src.get("api_url"):
        return []
    api_url = src["api_url"].strip()
    if api_url.lower().startswith("hpp://"):
        import juchang8_hpp as HPP
        cats = HPP.get_categories(api_url)
        if cats:
            _SRC_CAT_CACHE[source_id] = {"cats": cats, "expire_at": now + 3600}
            _disk_cache_set(disk_key, cats)
        return cats
    sep = "&" if "?" in api_url else "?"
    d, _ = _maccms_get_json(f"{api_url}{sep}ac=list&pg=1", timeout=timeout)
    if isinstance(d, dict):
        cats = [
            {"type_id": str(c.get("type_id")), "type_name": (c.get("type_name") or "").strip()}
            for c in (d.get("class") or [])
            if c.get("type_id") is not None and (c.get("type_name") or "").strip()
        ]
        if cats:
            _SRC_CAT_CACHE[source_id] = {"cats": cats, "expire_at": now + 3600}
            _disk_cache_set(disk_key, cats)
            return cats
    return []


def _warm_adult_vod_cache_from_items(src, items):
    """把已解析（或磁盘缓存命中）的列表项同步写入 _ADULT_VOD_CACHE，确保点进原生播放器秒开"""
    if not src or not isinstance(items, list):
        return
    now = int(time.time())
    if len(_ADULT_VOD_CACHE) > 3000:
        _ADULT_VOD_CACHE.clear()
    for it in items:
        vod_id_s = str(it.get("vod_id") or "").strip()
        if not vod_id_s:
            continue
        vid_key = f"col_adult_{src['id']}_{vod_id_s}"
        if vid_key in _ADULT_VOD_CACHE and _ADULT_VOD_CACHE[vid_key].get("expire_at", 0) > now:
            continue
        play_lines_raw = []
        for pl in (it.get("lines") or []):
            eps = [{"name": ep.get("name") or "正片", "url": ep.get("url") or ""} for ep in (pl.get("episodes") or []) if ep.get("url")]
            if eps:
                play_lines_raw.append({"from": pl.get("from") or "线路", "episodes": eps})
        if not play_lines_raw:
            continue
        _ADULT_VOD_CACHE[vid_key] = {
            "item": {
                "source_id": src["id"],
                "source_name": src["name"],
                "source_key": src["key"],
                "is_4k": int(src.get("is_4k") or 0),
                "vod_id": vod_id_s,
                "vod_name": (it.get("title") or "").strip(),
                "vod_pic": (it.get("poster") or "").strip(),
                "vod_actor": (it.get("actor") or "").strip(),
                "vod_director": "",
                "vod_year": (it.get("year") or "").strip(),
                "vod_area": (it.get("area") or "").strip(),
                "vod_remarks": (it.get("remarks") or "").strip(),
                "vod_content": "",
                "type_name": (it.get("type_name") or "").strip(),
                "play_lines": play_lines_raw,
            },
            "expire_at": now + 86400,
        }


_PREFETCH_INFLIGHT = set()
_PREFETCH_LOCK = threading.Lock()
_PREWARM_INFLIGHT = set()
_PREWARM_DAEMON_STARTED = False


def _prefetch_next_pages_async(source_id, type_id, cur_page, pagecount):
    """翻页预加载：用户浏览第 N 页时，后台静默缓存第 N+1、N+2 页到磁盘，点下一页 0ms 秒开"""
    targets = [p for p in (cur_page + 1, cur_page + 2) if 1 <= p <= int(pagecount or 1)]
    if not targets:
        return
    for pg in targets:
        disk_key = f"page_{int(source_id)}_{type_id or 'all'}_none_{pg}.json"
        if _disk_cache_get(disk_key, ttl=86400):
            continue
        inflight_key = (int(source_id), str(type_id or ""), int(pg))
        with _PREFETCH_LOCK:
            if inflight_key in _PREFETCH_INFLIGHT:
                continue
            _PREFETCH_INFLIGHT.add(inflight_key)

        def _worker(sid=int(source_id), tid=str(type_id or ""), p=int(pg), ik=inflight_key):
            try:
                browse_single_source(sid, q="", type_id=tid, page=p, timeout=18, force_refresh=False, _prefetch=False)
            except Exception:
                pass
            finally:
                with _PREFETCH_LOCK:
                    _PREFETCH_INFLIGHT.discard(ik)

        threading.Thread(target=_worker, daemon=True).start()


def prewarm_adult_source(source_id, max_cats=6, pages_per_cat=3):
    """后台预解析成人采集源：添加源或服务启动时自动拉取分类 + 前几页并写入磁盘缓存，打开直接秒进"""
    sid = int(source_id)
    with _PREFETCH_LOCK:
        if sid in _PREWARM_INFLIGHT:
            return False
        _PREWARM_INFLIGHT.add(sid)

    def _run():
        try:
            cats = get_source_categories(sid, timeout=12, force_refresh=False)
            if not cats:
                return
            tasks = []
            for idx, c in enumerate(cats[:12]):
                tid = c["type_id"]
                n_pages = pages_per_cat if idx < max_cats else 1
                for pg in range(1, n_pages + 1):
                    disk_key = f"page_{sid}_{tid}_none_{pg}.json"
                    if not _disk_cache_get(disk_key, ttl=86400):
                        tasks.append((tid, pg))
            if not tasks:
                return
            with ThreadPoolExecutor(max_workers=3) as pool:
                futs = [
                    pool.submit(browse_single_source, sid, "", tid, pg, 18, False, False)
                    for tid, pg in tasks
                ]
                for f in as_completed(futs):
                    try:
                        f.result()
                    except Exception:
                        pass
            print(f"[AdultPrewarm] 成人源 {sid} 后台预解析完成（共预热 {len(tasks)} 页）", flush=True)
        except Exception as e:
            print(f"[AdultPrewarm] 成人源 {sid} 预解析异常: {e}", flush=True)
        finally:
            with _PREFETCH_LOCK:
                _PREWARM_INFLIGHT.discard(sid)

    threading.Thread(target=_run, daemon=True).start()
    return True


def start_adult_prewarm_daemon():
    """启动午夜成人片源后台预解析守护线程（开机延迟 5 秒预热所有已启用成人源，每 6 小时自动保鲜）"""
    global _PREWARM_DAEMON_STARTED
    if _PREWARM_DAEMON_STARTED:
        return
    _PREWARM_DAEMON_STARTED = True

    def _loop():
        time.sleep(5)
        while True:
            try:
                srcs = list_sources(include_disabled=False, adult_only=True)
                for s in srcs:
                    prewarm_adult_source(s["id"], max_cats=6, pages_per_cat=3)
            except Exception:
                pass
            time.sleep(6 * 3600)

    threading.Thread(target=_loop, daemon=True).start()


def browse_single_source(source_id, q="", type_id="", page=1, timeout=18, force_refresh=False, _prefetch=True):
    """独立解析指定成人采集源（带 24h 磁盘持久化缓存 + 自动预加载后两页：解析一次后秒开）"""
    src = next((s for s in list_sources(include_disabled=True) if s["id"] == int(source_id)), None)
    if not src:
        return {"ok": False, "error": "未找到该采集源"}
    api_url = (src.get("api_url") or "").strip()
    if not api_url:
        return {"ok": False, "error": "采集源 API 地址为空"}

    q_s = (q or "").strip()
    tid_s = (type_id or "").strip()
    pg_i = max(1, int(page or 1))

    # 先取分类（命中磁盘缓存 0ms）；无搜索词且未指定分类时，默认选中第 1 个分类避免全表扫描超时
    cats = get_source_categories(source_id, timeout=12, force_refresh=force_refresh)
    if not q_s and not tid_s and cats:
        tid_s = cats[0]["type_id"]

    q_hash = hashlib.md5(q_s.encode("utf-8")).hexdigest()[:8] if q_s else "none"
    disk_key = f"page_{int(source_id)}_{tid_s or 'all'}_{q_hash}_{pg_i}.json"
    if not force_refresh:
        cached = _disk_cache_get(disk_key, ttl=86400)
        if isinstance(cached, dict) and cached.get("ok"):
            cached["categories"] = cats
            cached["active_type_id"] = tid_s
            _warm_adult_vod_cache_from_items(src, cached.get("items") or [])
            if _prefetch and not q_s:
                _prefetch_next_pages_async(source_id, tid_s, pg_i, cached.get("pagecount") or 1)
            return cached

    if api_url.lower().startswith("hpp://"):
        import juchang8_hpp as HPP
        res_h = HPP.browse(api_url, type_id=tid_s, q=q_s, page=pg_i, timeout=min(timeout, 15))
        if not res_h.get("ok"):
            stale = _disk_cache_get(disk_key, ttl=86400 * 30)
            if isinstance(stale, dict) and stale.get("ok"):
                stale["categories"] = cats
                stale["active_type_id"] = tid_s
                return stale
            return {"ok": False, "error": f"连接「{src['name']}」失败（{res_h.get('error')}）", "categories": cats, "active_type_id": tid_s}
        h_items = []
        for it in (res_h.get("items") or []):
            vod_id_s = str(it.get("vod_id") or "")
            h_items.append({
                "vod_id": vod_id_s,
                "title": it.get("title") or "",
                "poster": it.get("poster") or "",
                "remarks": it.get("remarks") or "",
                "type_name": it.get("type_name") or src["name"],
                "year": it.get("year") or "",
                "area": it.get("area") or "短剧",
                "actor": it.get("actor") or "",
                "time": "",
                "lines": [],
            })
        result = {
            "ok": True,
            "source": {"id": src["id"], "name": src["name"], "is_4k": int(src.get("is_4k") or 0), "latency_ms": src.get("latency_ms", -1)},
            "categories": res_h.get("categories") or cats,
            "active_type_id": res_h.get("active_type_id") or tid_s,
            "page": int(res_h.get("page") or pg_i),
            "pagecount": int(res_h.get("pagecount") or 1),
            "total": int(res_h.get("total") or len(h_items)),
            "items": h_items,
        }
        if h_items:
            _disk_cache_set(disk_key, result)
            if _prefetch and not q_s:
                _prefetch_next_pages_async(source_id, tid_s, pg_i, result["pagecount"])
        return result

    sep = "&" if "?" in api_url else "?"
    params = ["ac=detail", f"pg={pg_i}"]
    if q_s:
        params.append(f"wd={urllib.parse.quote(q_s)}")
    elif tid_s:
        params.append(f"t={urllib.parse.quote(tid_s)}")
    url = f"{api_url}{sep}{'&'.join(params)}"

    d, err = _maccms_get_json(url, timeout=timeout)
    if not isinstance(d, dict):
        # 若刷新失败但有旧磁盘缓存，回退旧缓存避免报错
        stale = _disk_cache_get(disk_key, ttl=86400 * 30)
        if isinstance(stale, dict) and stale.get("ok"):
            stale["categories"] = cats
            stale["active_type_id"] = tid_s
            return stale
        return {"ok": False, "error": f"连接「{src['name']}」失败（{err}），该源站可能当前不可达或被墙，请切换其他源站或在后台测速检查", "categories": cats, "active_type_id": tid_s}

    items = []
    for it in (d.get("list") or []):
        play_lines_raw = parse_maccms_play_url(it.get("vod_play_url") or "", it.get("vod_play_from") or "")
        if not play_lines_raw:
            continue
        lines = []
        for pl in play_lines_raw:
            eps = []
            for ep in (pl.get("episodes") or []):
                u_str = (ep.get("url") or "").strip()
                if not u_str.startswith("http"):
                    continue
                is_m3u8 = ".m3u8" in u_str.lower()
                is_mp4 = ".mp4" in u_str.lower()
                kind = "m3u8" if is_m3u8 else ("mp4" if is_mp4 else "player")
                proxy_u = (
                    f"/proxy?u={urllib.parse.quote(u_str, safe='')}&format=m3u8"
                    if is_m3u8
                    else (f"/proxy?u={urllib.parse.quote(u_str, safe='')}" if is_mp4 else u_str)
                )
                eps.append({
                    "name": ep.get("name") or "正片",
                    "url": u_str,
                    "proxy_url": proxy_u,
                    "kind": kind,
                })
            if eps:
                lines.append({"from": pl.get("play_from") or pl.get("from") or "线路", "episodes": eps})
        if not lines:
            continue
        vod_id_s = str(it.get("vod_id") or "")
        vid_key = f"col_adult_{src['id']}_{vod_id_s}"
        if len(_ADULT_VOD_CACHE) > 2000:
            _ADULT_VOD_CACHE.clear()
        _ADULT_VOD_CACHE[vid_key] = {
            "item": {
                "source_id": src["id"],
                "source_name": src["name"],
                "source_key": src["key"],
                "is_4k": int(src.get("is_4k") or 0),
                "vod_id": vod_id_s,
                "vod_name": (it.get("vod_name") or "").strip(),
                "vod_pic": (it.get("vod_pic") or "").strip(),
                "vod_actor": (it.get("vod_actor") or "").strip(),
                "vod_director": (it.get("vod_director") or "").strip(),
                "vod_year": (it.get("vod_year") or "").strip(),
                "vod_area": (it.get("vod_area") or "").strip(),
                "vod_remarks": (it.get("vod_remarks") or "").strip(),
                "vod_content": (it.get("vod_content") or it.get("vod_blurb") or "").strip(),
                "type_name": (it.get("type_name") or "").strip(),
                "play_lines": play_lines_raw,
            },
            "expire_at": int(time.time()) + 7200,
        }
        items.append({
            "vod_id": vod_id_s,
            "title": (it.get("vod_name") or "").strip(),
            "poster": (it.get("vod_pic") or "").strip(),
            "remarks": (it.get("vod_remarks") or "").strip(),
            "type_name": (it.get("type_name") or "").strip(),
            "year": (it.get("vod_year") or "").strip(),
            "area": (it.get("vod_area") or "").strip(),
            "actor": (it.get("vod_actor") or "").strip(),
            "time": (it.get("vod_time") or "").strip(),
            "lines": lines,
        })

    result = {
        "ok": True,
        "source": {"id": src["id"], "name": src["name"], "is_4k": int(src.get("is_4k") or 0), "latency_ms": src.get("latency_ms", -1)},
        "categories": cats,
        "active_type_id": tid_s,
        "page": int(d.get("page") or pg_i),
        "pagecount": int(d.get("pagecount") or 1),
        "total": int(d.get("total") or len(items)),
        "items": items,
    }
    if items:
        _disk_cache_set(disk_key, result)
        if _prefetch and not q_s:
            _prefetch_next_pages_async(source_id, tid_s, pg_i, result["pagecount"])
    return result


def _db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_collector_db():
    """初始化采集源表结构及默认内置源"""
    with _db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS collector_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE,
            name TEXT,
            api_url TEXT,
            api_type TEXT DEFAULT 'maccms_json',
            is_4k INTEGER DEFAULT 0,
            is_adult INTEGER DEFAULT 0,
            is_enabled INTEGER DEFAULT 1,
            is_custom INTEGER DEFAULT 0,
            category_mapping TEXT DEFAULT '{}',
            weight INTEGER DEFAULT 50,
            latency_ms INTEGER DEFAULT -1,
            last_tested_at INTEGER DEFAULT 0,
            created_at INTEGER DEFAULT 0
        )
        """)
        # 兼容旧表自动补齐 is_adult 字段（午夜剧场专属成人源隔离标志）
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collector_sources)").fetchall()}
        if "is_adult" not in cols:
            conn.execute("ALTER TABLE collector_sources ADD COLUMN is_adult INTEGER DEFAULT 0")
        # 补齐默认源
        now = int(time.time())
        for s in DEFAULT_SOURCES:
            conn.execute("""
            INSERT OR IGNORE INTO collector_sources 
            (key, name, api_url, api_type, is_4k, is_enabled, is_custom, weight, category_mapping, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (s["key"], s["name"], s["api_url"], s["api_type"], s["is_4k"],
                  s["is_enabled"], s["is_custom"], s["weight"], s["category_mapping"], now))
        conn.commit()


def list_sources(include_disabled=True, adult_only=None):
    """获取采集源列表；adult_only=False 仅普通源，adult_only=True 仅午夜剧场源，None 返回全部"""
    init_collector_db()
    with _db() as conn:
        conds = []
        if not include_disabled:
            conds.append("is_enabled=1")
        if adult_only is True:
            conds.append("COALESCE(is_adult,0)=1")
        elif adult_only is False:
            conds.append("COALESCE(is_adult,0)=0")
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        rows = conn.execute(f"SELECT * FROM collector_sources{where} ORDER BY weight DESC, id ASC").fetchall()
        return [dict(r) for r in rows]


def add_source(name, api_url, is_4k=0, is_custom=1, weight=50, category_mapping="{}", is_adult=0):
    """添加采集源（支持自定义 4K 或 午夜剧场专属成人源）"""
    init_collector_db()
    key = "src_" + hashlib.md5(f"{api_url}_{time.time()}".encode()).hexdigest()[:8]
    now = int(time.time())
    with _db() as conn:
        cur = conn.execute("""
        INSERT INTO collector_sources 
        (key, name, api_url, api_type, is_4k, is_adult, is_enabled, is_custom, weight, category_mapping, created_at)
        VALUES (?, ?, ?, 'maccms_json', ?, ?, 1, ?, ?, ?, ?)
        """, (key, name, api_url.strip(), 1 if is_4k else 0, 1 if is_adult else 0, is_custom, weight, category_mapping, now))
        new_id = cur.lastrowid
        conn.commit()
    if is_adult and new_id:
        prewarm_adult_source(new_id, max_cats=6, pages_per_cat=3)
    return key


def update_source(source_id, name, api_url, is_4k, weight, category_mapping="{}"):
    """更新采集源配置"""
    with _db() as conn:
        conn.execute("""
        UPDATE collector_sources 
        SET name=?, api_url=?, is_4k=?, weight=?, category_mapping=?
        WHERE id=?
        """, (name, api_url.strip(), 1 if is_4k else 0, weight, category_mapping, source_id))
        conn.commit()
    return True


def toggle_source(source_id, enabled=None):
    """启用/停用采集源"""
    with _db() as conn:
        if enabled is None:
            conn.execute("UPDATE collector_sources SET is_enabled = CASE WHEN is_enabled=1 THEN 0 ELSE 1 END WHERE id=?", (source_id,))
        else:
            conn.execute("UPDATE collector_sources SET is_enabled = ? WHERE id=?", (1 if enabled else 0, source_id))
        conn.commit()
    return True


def delete_source(source_id):
    """删除采集源（仅自定义采集源可删）"""
    with _db() as conn:
        conn.execute("DELETE FROM collector_sources WHERE id=? AND is_custom=1", (source_id,))
        conn.commit()
    return True


def test_source_latency(source_id):
    """测试指定采集源的网络延迟"""
    with _db() as conn:
        row = conn.execute("SELECT * FROM collector_sources WHERE id=?", (source_id,)).fetchone()
        if not row:
            return -1
        url = row["api_url"]
    
    # 构造轻量级测试请求：拉取第1页列表
    t0 = time.time()
    latency = -1
    if str(url or "").strip().lower().startswith("hpp://"):
        try:
            import juchang8_hpp as HPP
            res_h = HPP.browse(url, page=1, timeout=8)
            if res_h and res_h.get("ok"):
                latency = int((time.time() - t0) * 1000)
        except Exception:
            latency = -1
    else:
        test_url = url.rstrip("/")
        sep = "&" if "?" in test_url else "?"
        test_url = f"{test_url}{sep}ac=list&pagesize=1"
        try:
            r = requests.get(test_url, timeout=5, headers={"User-Agent": "Mozilla/5.0 Juchang8Collector/1.0"})
            if r.status_code == 200:
                latency = int((time.time() - t0) * 1000)
        except Exception:
            latency = -1
    
    now = int(time.time())
    with _db() as conn:
        conn.execute("UPDATE collector_sources SET latency_ms=?, last_tested_at=? WHERE id=?", (latency, now, source_id))
        conn.commit()
    return latency


def parse_maccms_play_url(vod_play_url_raw, vod_play_from_raw=""):
    """解析苹果CMS的 vod_play_url 字段：
    支持多播放器、多集数提取，如：第01集$https://...m3u8#第02集$https://...m3u8
    """
    if not vod_play_url_raw:
        return []
    groups = vod_play_url_raw.split("$$$")
    froms = vod_play_from_raw.split("$$$") if vod_play_from_raw else []
    
    parsed_lines = []
    for g_idx, group in enumerate(groups):
        play_from = froms[g_idx] if g_idx < len(froms) else f"line_{g_idx+1}"
        episodes = []
        for item in group.split("#"):
            item = item.strip()
            if not item:
                continue
            if "$" in item:
                parts = item.split("$", 1)
                title, url = parts[0].strip(), parts[1].strip()
            else:
                title, url = f"第{len(episodes)+1}集", item.strip()
            if url:
                episodes.append({"title": title, "url": url})
        if episodes:
            parsed_lines.append({
                "play_from": play_from,
                "episodes": episodes
            })
    return parsed_lines


def query_single_source(source, keyword, timeout=6):
    """单个采集源检索"""
    base_url = source["api_url"].rstrip("/")
    sep = "&" if "?" in base_url else "?"
    req_url = f"{base_url}{sep}ac=detail&wd={urllib.parse.quote(keyword)}"
    try:
        r = requests.get(req_url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 Juchang8Collector/1.0"})
        if r.status_code != 200:
            return []
        data = r.json()
        vod_list = data.get("list") or []
        res = []
        for v in vod_list:
            res.append({
                "vod_id": v.get("vod_id"),
                "vod_name": v.get("vod_name"),
                "vod_pic": v.get("vod_pic") or "",
                "vod_actor": v.get("vod_actor") or "",
                "vod_director": v.get("vod_director") or "",
                "vod_year": v.get("vod_year") or "",
                "vod_area": v.get("vod_area") or "",
                "vod_class": v.get("vod_class") or "",
                "vod_remarks": v.get("vod_remarks") or "",
                "vod_content": v.get("vod_content") or "",
                "type_name": v.get("type_name") or "",
                "source_id": source["id"],
                "source_name": source["name"],
                "source_key": source["key"],
                "is_4k": source["is_4k"],
                "play_lines": parse_maccms_play_url(v.get("vod_play_url", ""), v.get("vod_play_from", ""))
            })
        return res
    except Exception:
        return []


def search_all_sources(keyword, only_4k=False, timeout=6, adult_only=False):
    """并发查询已启用的采集源（默认 adult_only=False 严格隔离午夜剧场成人源；午夜剧场传 adult_only=True）"""
    sources = list_sources(include_disabled=False, adult_only=adult_only)
    if only_4k:
        sources = [s for s in sources if s["is_4k"] == 1]
    if not sources:
        return []
    
    all_results = []
    with ThreadPoolExecutor(max_workers=min(len(sources), 8)) as executor:
        future_map = {executor.submit(query_single_source, s, keyword, timeout): s for s in sources}
        for future in as_completed(future_map):
            try:
                items = future.result()
                if items:
                    all_results.extend(items)
            except Exception:
                pass
    
    # 聚合并按片名分组（同一影片汇聚各源的不同线路）
    merged = {}
    for it in all_results:
        clean_name = it["vod_name"].strip()
        if clean_name not in merged:
            merged[clean_name] = {
                "vod_name": clean_name,
                "vod_pic": it["vod_pic"],
                "vod_actor": it["vod_actor"],
                "vod_director": it["vod_director"],
                "vod_year": it["vod_year"],
                "vod_remarks": it["vod_remarks"],
                "vod_content": it["vod_content"],
                "type_name": it["type_name"],
                "has_4k": it["is_4k"] == 1,
                "sources": []
            }
        else:
            if it["is_4k"]:
                merged[clean_name]["has_4k"] = True
            if not merged[clean_name]["vod_pic"] and it["vod_pic"]:
                merged[clean_name]["vod_pic"] = it["vod_pic"]
        
        merged[clean_name]["sources"].append({
            "source_id": it["source_id"],
            "source_name": it["source_name"],
            "source_key": it["source_key"],
            "is_4k": it["is_4k"],
            "vod_id": it["vod_id"],
            "play_lines": it["play_lines"]
        })
    
    # 转为列表并优先展示 4K 影片
    res_list = list(merged.values())
    res_list.sort(key=lambda x: (x["has_4k"], len(x["sources"])), reverse=True)
    return res_list


def build_local_line_options(title, episode_index=1, adult_only=False):
    """根据片名和集数（从 1 开始），在本地启用的采集源中快速匹配出可直接播放的线路列表。
    默认 adult_only=False 仅匹配普通采集源，严格与午夜剧场成人源隔离；午夜剧场传 adult_only=True。
    """
    if not title:
        return []
    
    # 查找本地是否有缓存
    cache_key = f"local_lines:{'adult' if adult_only else 'normal'}:{title}:{episode_index}"
    now = int(time.time())
    if cache_key in _RESOLVE_CACHE:
        cache_item = _RESOLVE_CACHE[cache_key]
        if cache_item["expire_at"] > now:
            return cache_item["data"]
    
    search_res = search_all_sources(title, timeout=4, adult_only=adult_only)
    if not search_res:
        return []
    
    # 找到最匹配的影片
    target_movie = None
    for m in search_res:
        if m["vod_name"] == title or title in m["vod_name"]:
            target_movie = m
            break
    if not target_movie:
        target_movie = search_res[0]
    
    lines = []
    # 4K 源绝对置顶
    sources_sorted = sorted(target_movie["sources"], key=lambda s: s.get("is_4k", 0), reverse=True)
    priority = 2000
    for s in sources_sorted:
        is_4k = s["is_4k"] == 1
        s_name = s["source_name"]
        for p_idx, pl in enumerate(s["play_lines"]):
            eps = pl.get("episodes") or []
            if not eps:
                continue
            
            # 找到对应集数（若只有1集通常为电影）
            target_ep = None
            if len(eps) == 1:
                target_ep = eps[0]
            elif 0 <= episode_index - 1 < len(eps):
                target_ep = eps[episode_index - 1]
            else:
                target_ep = eps[0]
            
            stream_url = target_ep.get("url")
            if not stream_url:
                continue
            
            # 自动规整网页跳转层，直接获取真实 m3u8 直链
            if ("/play/" in stream_url or "/share/" in stream_url) and not (".m3u8" in stream_url or ".mp4" in stream_url):
                stream_url = stream_url.rstrip("/") + "/index.m3u8"
            
            quality_tag = " [4K蓝光]" if is_4k else " [1080P]"
            line_label = f"{s_name}{quality_tag} - 线路{p_idx+1}"
            lines.append({
                "id": f"local:{s['source_key']}:{s['vod_id']}:{p_idx+1}",
                "label": line_label,
                "url": stream_url,
                "url_kind": "hls" if ".m3u8" in stream_url else "mp4",
                "resolved": True,
                "resolve_required": False,
                "play_from": s["source_key"],
                "preference_weight": priority,
                "default_priority": is_4k,
                "is_4k": is_4k,
                "is_local_collector": True
            })
            priority -= 10

    # 存入缓存 2 小时 (7200 秒)
    _RESOLVE_CACHE[cache_key] = {"data": lines, "expire_at": now + 7200}
    return lines


# 初始化表结构
init_collector_db()

if __name__ == "__main__":
    print("=== Juchang8 Collector Initialized ===")
    srcs = list_sources()
    print(f"Total Sources: {len(srcs)}")
    for s in srcs:
        print(f"  [{s['id']}] {s['name']} (4K={s['is_4k']}) -> {s['api_url']}")
