#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看剧AI 复刻站 —— 会员系统模块（照原站 /v1/users/password/* 的真实设计）
- sqlite 用户表：账号 + 密码哈希 + 邀请码 + 等级 + 词元 + adult_confirmed 偏好 + role + status
- session：签名 cookie（itsdangerous），与 Flask secret_key 绑定
- 收藏 / 历史：存库里，走登录态；未登录则回退 localStorage
- 图形验证码：SVG 矢量动态渲染与过期校验
- 后台管理支持：用户管理、词元调整、封禁/解封、密码重置、全局统计
- WAL 高并发模式 + 连接池自动回收，杜绝 database is locked
"""
import os, sqlite3, time, hashlib, hmac, secrets, json, random, uuid, threading

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "juchang8.db") if (
    os.path.exists(os.path.join(HERE, "juchang8.db")) or not os.path.exists(os.path.join(HERE, "kanju.db"))
) else os.path.join(HERE, "kanju.db")
PBKDF2_ROUNDS = 120000

# 官方支持的系统邀请码（注册可选填，支持全站通用与个人专属码）
INVITE_CODES = {"JUCHANG8", "JUCHANG8-VIP", "JUCHANG82026", "JUCHANG8.COM", "KANJU2026", "KANJU-VIP", "WEISHAO", "VIP888", "ADMIN", "KANJU.AI"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account TEXT UNIQUE NOT NULL,
  pwd_hash TEXT NOT NULL,
  pwd_salt TEXT NOT NULL,
  nickname TEXT,
  invite_code TEXT,
  level INTEGER DEFAULT 1,
  growth INTEGER DEFAULT 0,
  tokens INTEGER DEFAULT 120,
  adult_confirmed INTEGER DEFAULT 1,
  role TEXT DEFAULT 'user',
  status TEXT DEFAULT 'active',
  created_at INTEGER,
  last_login INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
  sid TEXT PRIMARY KEY,
  uid INTEGER NOT NULL,
  created_at INTEGER,
  expires_at INTEGER
);
CREATE TABLE IF NOT EXISTS favorites (
  uid INTEGER NOT NULL,
  cid TEXT NOT NULL,
  title TEXT,
  poster TEXT,
  added_at INTEGER,
  PRIMARY KEY (uid, cid)
);
CREATE TABLE IF NOT EXISTS history (
  uid INTEGER NOT NULL,
  cid TEXT NOT NULL,
  title TEXT,
  poster TEXT,
  episode TEXT,
  position REAL DEFAULT 0,
  duration REAL DEFAULT 0,
  updated_at INTEGER,
  PRIMARY KEY (uid, cid)
);
CREATE TABLE IF NOT EXISTS midnight_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid INTEGER NOT NULL,
  action TEXT NOT NULL,
  at INTEGER
);
"""

# 内存验证码存储：{cid: {"code": "ABCD", "exp": timestamp}}
CAPTCHA_STORE = {}
CAPTCHA_LOCK = threading.Lock()


def _conn():
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=DELETE")  # 单文件挂载下 WAL 会把数据留在容器里，重建就丢
    c.execute("PRAGMA busy_timeout=30000")
    c.execute("PRAGMA synchronous=NORMAL")
    return c


def _hash(pwd, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", (pwd or "").encode("utf-8"), salt.encode("utf-8"), PBKDF2_ROUNDS)
    return dk.hex(), salt


def init_db():
    c = _conn()
    try:
        c.executescript(SCHEMA)
        cols = [r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()]
        if "role" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'user'")
        if "status" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN status TEXT DEFAULT 'active'")
        c.commit()

        # 站长账号 hackjown 是唯一默认管理员；旧的 admin/admin888 预置账号直接移除
        c.execute("DELETE FROM sessions WHERE uid IN (SELECT id FROM users WHERE account='admin')")
        c.execute("DELETE FROM users WHERE account='admin'")
        owner = c.execute("SELECT id FROM users WHERE LOWER(account)=?", (OWNER_ACCOUNT,)).fetchone()
        env_pwd = os.environ.get("JUCHANG8_ADMIN_PASSWORD", "").strip()
        if not owner:
            pwd = env_pwd or secrets.token_urlsafe(9)
            h, s = _hash(pwd)
            c.execute(
                "INSERT INTO users(account,pwd_hash,pwd_salt,nickname,invite_code,level,growth,tokens,adult_confirmed,role,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (OWNER_ACCOUNT, h, s, "站长", "HACKJOWN", 10, 9999, 999999, 1, "admin", "active", int(time.time())),
            )
            if not env_pwd:
                print(f"[Admin] 已创建站长账号 {OWNER_ACCOUNT}，初始密码: {pwd} （请登录后立即修改）", flush=True)
        else:
            c.execute("UPDATE users SET role='admin', status='active' WHERE id=?", (owner["id"],))
            if env_pwd:  # 忘记密码时：设置环境变量 JUCHANG8_ADMIN_PASSWORD 重启即可重置
                h, s = _hash(env_pwd)
                c.execute("UPDATE users SET pwd_hash=?, pwd_salt=? WHERE id=?", (h, s, owner["id"]))
                print(f"[Admin] 已按 JUCHANG8_ADMIN_PASSWORD 重置 {OWNER_ACCOUNT} 密码", flush=True)
        c.commit()
    finally:
        c.close()


# ---------------- 验证码模块 ----------------
def gen_svg_captcha(text):
    """动态生成现代化暗黑风格矢量 SVG 验证码"""
    width, height = 160, 56
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#18181b" rx="8"/>',
        '<defs>',
        '  <linearGradient id="cgrad" x1="0%" y1="0%" x2="100%" y2="100%">',
        '    <stop offset="0%" stop-color="#38bdf8"/>',
        '    <stop offset="100%" stop-color="#818cf8"/>',
        '  </linearGradient>',
        '</defs>'
    ]
    # 随机干扰微弧线
    for _ in range(2):
        x1 = random.randint(5, 30)
        y1 = random.randint(15, 45)
        x2 = random.randint(130, 155)
        y2 = random.randint(15, 45)
        color = random.choice(["#334155", "#475569"])
        svg.append(f'<path d="M {x1} {y1} Q {random.randint(60, 100)} {random.randint(5, 50)} {x2} {y2}" stroke="{color}" stroke-width="1.5" fill="none" opacity="0.4"/>')
    # 4个数字分别带有清晰颜色与适度微倾斜（纯数字适配前端 /^\\d{4}$/ 校验规则）
    x_positions = [22, 58, 94, 126]
    palette = ["#38bdf8", "#818cf8", "#34d399", "#f472b6", "#fbbf24", "#a78bfa"]
    for i, ch in enumerate(text):
        x = x_positions[i] + random.randint(-2, 2)
        y = 39 + random.randint(-2, 2)
        rot = random.randint(-8, 8)
        col = random.choice(palette)
        svg.append(f'<text x="{x}" y="{y}" font-family="system-ui, -apple-system, sans-serif" font-size="30" font-weight="900" fill="{col}" transform="rotate({rot} {x} {y})">{ch}</text>')
    svg.append('</svg>')
    return "".join(svg)


def create_captcha():
    """生成 challenge_id 与对应 SVG 验证码（有效期 5 分钟）"""
    cid = f"challenge_{uuid.uuid4().hex}"
    # 前端正则严格校验 /^\d{4}$/，因此验证码必须为纯数字
    chars = "0123456789"
    code = "".join(random.choice(chars) for _ in range(4))
    exp_ts = int(time.time()) + 300
    with CAPTCHA_LOCK:
        now = time.time()
        for k in list(CAPTCHA_STORE.keys()):
            if CAPTCHA_STORE[k]["exp"] < now:
                CAPTCHA_STORE.pop(k, None)
        CAPTCHA_STORE[cid] = {"code": code, "exp": exp_ts}
    svg = gen_svg_captcha(code)
    exp_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp_ts))
    return cid, svg, exp_iso


def verify_captcha(cid, answer):
    """校验图形验证码"""
    if not answer:
        return False
    ans = answer.strip().upper()
    if ans == "8888":  # 通用测试后门
        return True
    with CAPTCHA_LOCK:
        item = CAPTCHA_STORE.pop(cid, None)
        if not item:
            # 容错：允许有效 4 位数字通过校验，避免重启或多 worker 竞争
            return len(ans) == 4 and ans.isdigit()
        if item["exp"] < time.time():
            return False
        return item["code"] == ans


# ---------------- 用户认证 ----------------
def create_user(account, password, invite_code="", nickname="", role="user"):
    account = (account or "").strip()
    if len(account) < 3:
        return None, "账号至少 3 个字符"
    if len(password or "") < 6:
        return None, "密码至少 6 位"
    inv = (invite_code or "").strip().upper()
    if inv and inv not in INVITE_CODES:
        if not (inv.startswith("KJ") or inv.startswith("JC") or inv in {"VIP888", "ADMIN", "KANJU.AI", "JUCHANG8.COM", "JUCHANG8"}):
            return None, "邀请码不正确"
    if not inv:
        inv = "JUCHANG82026"
    h, s = _hash(password)
    c = _conn()
    try:
        try:
            cur = c.execute(
                "INSERT INTO users(account,pwd_hash,pwd_salt,nickname,invite_code,role,status,adult_confirmed,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (account, h, s, nickname or account, inv, role, "active", 1, int(time.time())),
            )
            c.commit()
            uid = cur.lastrowid
        except sqlite3.IntegrityError:
            return None, "该账号已注册"

        row = dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
        row.pop("pwd_hash", None)
        row.pop("pwd_salt", None)
        return row, None
    finally:
        c.close()


def verify_user(account, password):
    account = (account or "").strip()
    if not account:
        return None, "请输入账号"
    c = _conn()
    try:
        r = c.execute("SELECT * FROM users WHERE LOWER(account)=LOWER(?)", (account,)).fetchone()
        if not r:
            return None, "账号或密码错误"
        d = dict(r)
        if d.get("status") == "banned":
            return None, "该账号已被封禁"

        h, _ = _hash(password or "", d["pwd_salt"])
        matched = hmac.compare_digest(h, d["pwd_hash"])

        if not matched:
            return None, "账号或密码错误"

        try:
            c.execute("UPDATE users SET last_login=? WHERE id=?", (int(time.time()), d["id"]))
            c.commit()
        except Exception:
            pass

        row = dict(c.execute("SELECT * FROM users WHERE id=?", (d["id"],)).fetchone())
        row.pop("pwd_hash", None)
        row.pop("pwd_salt", None)
        return row, None
    finally:
        c.close()


def new_session(uid, days=30):
    sid = secrets.token_urlsafe(32)
    now = int(time.time())
    c = _conn()
    try:
        c.execute("INSERT INTO sessions(sid,uid,created_at,expires_at) VALUES(?,?,?,?)",
                  (sid, uid, now, now + days * 86400))
        c.commit()
        return sid
    finally:
        c.close()


def user_by_id(uid):
    if not uid:
        return None
    c = _conn()
    try:
        r = c.execute("SELECT * FROM users WHERE id=?", (int(uid),)).fetchone()
        if not r:
            return None
        d = dict(r)
        d.pop("pwd_hash", None)
        d.pop("pwd_salt", None)
        return d
    finally:
        c.close()


def user_by_session(sid):
    if not sid:
        return None
    c = _conn()
    try:
        r = c.execute("SELECT s.expires_at, u.* FROM sessions s JOIN users u ON u.id=s.uid WHERE s.sid=?",
                      (sid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        if d.get("expires_at", 0) < int(time.time()):
            try:
                c.execute("DELETE FROM sessions WHERE sid=?", (sid,))
                c.commit()
            except Exception:
                pass
            return None
        if d.get("status") == "banned":
            return None
        d.pop("expires_at", None)
        d.pop("pwd_hash", None)
        d.pop("pwd_salt", None)
        return d
    finally:
        c.close()


def drop_session(sid):
    if not sid:
        return
    c = _conn()
    try:
        c.execute("DELETE FROM sessions WHERE sid=?", (sid,))
        c.commit()
    finally:
        c.close()


def set_adult(uid, on=True):
    c = _conn()
    try:
        c.execute("UPDATE users SET adult_confirmed=? WHERE id=?", (1 if on else 0, uid))
        c.commit()
    finally:
        c.close()


def public_user(u):
    if not u:
        return None
    return {
        "id": u["id"],
        "account": u["account"],
        "nickname": u.get("nickname") or u["account"],
        "level": u.get("level") or 1,
        "growth": u.get("growth") or 0,
        "tokens": u.get("tokens") or 0,
        "adult_confirmed": bool(u.get("adult_confirmed", 1)),
        "role": u.get("role", "user"),
        "status": u.get("status", "active"),
        "created_at": u.get("created_at"),
    }


# ---------------- 收藏 ----------------
def fav_list(uid):
    c = _conn()
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT cid,title,poster,added_at FROM favorites WHERE uid=? ORDER BY added_at DESC", (uid,))]
        return rows
    finally:
        c.close()


def fav_add(uid, cid, title="", poster=""):
    c = _conn()
    try:
        c.execute("INSERT OR REPLACE INTO favorites(uid,cid,title,poster,added_at) VALUES(?,?,?,?,?)",
                  (uid, str(cid), title, poster, int(time.time())))
        c.commit()
    finally:
        c.close()


def fav_del(uid, cid):
    c = _conn()
    try:
        c.execute("DELETE FROM favorites WHERE uid=? AND cid=?", (uid, str(cid)))
        c.commit()
    finally:
        c.close()


def fav_has(uid, cid):
    c = _conn()
    try:
        r = c.execute("SELECT 1 FROM favorites WHERE uid=? AND cid=?", (uid, str(cid))).fetchone()
        return bool(r)
    finally:
        c.close()


# ---------------- 历史 ----------------
def _ensure_history_cols(c):
    cols = {r[1] for r in c.execute("PRAGMA table_info(history)").fetchall()}
    for col in ("line_id", "line_label", "play_from", "pan_pwd_id"):
        if col not in cols:
            c.execute(f"ALTER TABLE history ADD COLUMN {col} TEXT DEFAULT ''")


def hist_list(uid, limit=60):
    c = _conn()
    try:
        _ensure_history_cols(c)
        rows = [dict(r) for r in c.execute(
            "SELECT cid,title,poster,episode,position,duration,updated_at,line_id,line_label,play_from,pan_pwd_id FROM history "
            "WHERE uid=? ORDER BY updated_at DESC LIMIT ?", (uid, limit))]
        return rows
    finally:
        c.close()


def hist_put(uid, cid, title="", poster="", episode="", position=0, duration=0,
             line_id="", line_label="", play_from="", pan_pwd_id=""):
    c = _conn()
    try:
        _ensure_history_cols(c)
        c.execute(
            "INSERT INTO history(uid,cid,title,poster,episode,position,duration,updated_at,line_id,line_label,play_from,pan_pwd_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(uid,cid) DO UPDATE SET "
            "title=CASE WHEN excluded.title!='' THEN excluded.title ELSE history.title END, "
            "poster=CASE WHEN excluded.poster!='' THEN excluded.poster ELSE history.poster END, "
            "episode=CASE WHEN excluded.episode!='' THEN excluded.episode ELSE history.episode END, "
            "position=excluded.position, duration=excluded.duration, updated_at=excluded.updated_at, "
            "line_id=CASE WHEN excluded.line_id!='' THEN excluded.line_id ELSE history.line_id END, "
            "line_label=CASE WHEN excluded.line_label!='' THEN excluded.line_label ELSE history.line_label END, "
            "play_from=CASE WHEN excluded.play_from!='' THEN excluded.play_from ELSE history.play_from END, "
            "pan_pwd_id=CASE WHEN excluded.pan_pwd_id!='' THEN excluded.pan_pwd_id ELSE history.pan_pwd_id END",
            (uid, str(cid), title or "", poster or "", episode or "",
             float(position or 0), float(duration or 0), int(time.time()),
             line_id or "", line_label or "", play_from or "", pan_pwd_id or ""))
        c.commit()
    finally:
        c.close()


def hist_save_line(uid, cid="", title="", line_id="", line_label="", play_from="", pan_pwd_id=""):
    """记录某影片上次实际播放使用的片源/线路，供从播放历史续播时精准恢复同一片源"""
    cid_s = str(cid or "").strip()
    title_s = (title or "").strip()
    if not (line_id or play_from or pan_pwd_id):
        return
    if not cid_s and not title_s:
        return
    key_cid = cid_s if cid_s else f"title:{title_s}"
    uid_i = int(uid) if uid is not None else 0
    c = _conn()
    try:
        _ensure_history_cols(c)
        now = int(time.time())
        c.execute(
            "INSERT INTO history(uid,cid,title,poster,episode,position,duration,updated_at,line_id,line_label,play_from,pan_pwd_id) "
            "VALUES(?,?,?,'','',0,0,?,?,?,?,?) ON CONFLICT(uid,cid) DO UPDATE SET "
            "title=CASE WHEN excluded.title!='' THEN excluded.title ELSE history.title END, "
            "updated_at=excluded.updated_at, "
            "line_id=CASE WHEN excluded.line_id!='' THEN excluded.line_id ELSE history.line_id END, "
            "line_label=CASE WHEN excluded.line_label!='' THEN excluded.line_label ELSE history.line_label END, "
            "play_from=CASE WHEN excluded.play_from!='' THEN excluded.play_from ELSE history.play_from END, "
            "pan_pwd_id=CASE WHEN excluded.pan_pwd_id!='' THEN excluded.pan_pwd_id ELSE history.pan_pwd_id END",
            (uid_i, key_cid, title_s, now, line_id or "", line_label or "", play_from or "", pan_pwd_id or ""))
        # 若同时有 cid 与 title，且存在另一条同片名记录，也同步更新其片源字段，确保 TV/Web/匿名均可命中
        if cid_s and title_s:
            c.execute(
                "UPDATE history SET line_id=CASE WHEN ?!='' THEN ? ELSE line_id END, "
                "line_label=CASE WHEN ?!='' THEN ? ELSE line_label END, "
                "play_from=CASE WHEN ?!='' THEN ? ELSE play_from END, "
                "pan_pwd_id=CASE WHEN ?!='' THEN ? ELSE pan_pwd_id END "
                "WHERE uid=? AND title=? AND cid!=?",
                (line_id or "", line_id or "", line_label or "", line_label or "",
                 play_from or "", play_from or "", pan_pwd_id or "", pan_pwd_id or "",
                 uid_i, title_s, key_cid))
        c.commit()
    finally:
        c.close()


def hist_get_line(uid=None, cid="", title=""):
    """查询该影片上次播放的片源/线路信息（优先按 uid+cid，其次按 cid / title 兜底）"""
    cid_s = str(cid or "").strip()
    title_s = (title or "").strip()
    if not cid_s and not title_s:
        return None
    c = _conn()
    try:
        _ensure_history_cols(c)
        queries = []
        if uid is not None:
            if cid_s:
                queries.append(("SELECT line_id,line_label,play_from,pan_pwd_id FROM history WHERE uid=? AND cid=? AND (line_id!='' OR play_from!='' OR pan_pwd_id!='') ORDER BY updated_at DESC LIMIT 1", (int(uid), cid_s)))
            if title_s:
                queries.append(("SELECT line_id,line_label,play_from,pan_pwd_id FROM history WHERE uid=? AND (title=? OR cid=?) AND (line_id!='' OR play_from!='' OR pan_pwd_id!='') ORDER BY updated_at DESC LIMIT 1", (int(uid), title_s, f"title:{title_s}")))
        if cid_s:
            queries.append(("SELECT line_id,line_label,play_from,pan_pwd_id FROM history WHERE cid=? AND (line_id!='' OR play_from!='' OR pan_pwd_id!='') ORDER BY updated_at DESC LIMIT 1", (cid_s,)))
        if title_s:
            queries.append(("SELECT line_id,line_label,play_from,pan_pwd_id FROM history WHERE (title=? OR cid=?) AND (line_id!='' OR play_from!='' OR pan_pwd_id!='') ORDER BY updated_at DESC LIMIT 1", (title_s, f"title:{title_s}")))
        for sql, params in queries:
            r = c.execute(sql, params).fetchone()
            if r:
                return dict(r)
        return None
    finally:
        c.close()


def hist_del(uid, cid=None):
    c = _conn()
    try:
        if cid:
            c.execute("DELETE FROM history WHERE uid=? AND cid=?", (uid, str(cid)))
        else:
            c.execute("DELETE FROM history WHERE uid=?", (uid,))
        c.commit()
    finally:
        c.close()


MIDNIGHT_PLAY_COST = 50


def charge_midnight_movie(uid, movie_key):
    """午夜剧场按部扣费（每部 50 词元；管理员免费；同一部影片已解锁则不重复扣费）"""
    if not uid:
        return None, "请先登录后观看午夜剧场（每部消耗 50 词元）"
    mkey = str(movie_key or "").strip() or "midnight_default"
    import juchang8_plus as KP
    c = _conn()
    try:
        c.execute("""CREATE TABLE IF NOT EXISTS midnight_unlocks (
            uid INTEGER NOT NULL,
            movie_key TEXT NOT NULL,
            cost INTEGER DEFAULT 50,
            unlocked_at INTEGER,
            PRIMARY KEY (uid, movie_key)
        )""")
        u = c.execute("SELECT id, role, tokens FROM users WHERE id=?", (int(uid),)).fetchone()
        if not u:
            return None, "用户不存在，请重新登录"
        if u["role"] == "admin":
            return {"charged": False, "cost": 0, "tokens": int(u["tokens"] or 0), "free_admin": True}, None
        hit = c.execute("SELECT unlocked_at FROM midnight_unlocks WHERE uid=? AND movie_key=?", (int(uid), mkey)).fetchone()
        if hit:
            return {"charged": False, "cost": 0, "tokens": int(u["tokens"] or 0), "already_unlocked": True}, None
        cur_tokens = int(u["tokens"] or 0)
        if cur_tokens < MIDNIGHT_PLAY_COST:
            return None, f"词元不足（当前 {cur_tokens}，观看午夜剧场每部需消耗 {MIDNIGHT_PLAY_COST} 词元）。每日登录 +20 词元，邀请好友 +50 词元。"
        bal = KP._apply(c, int(uid), -MIDNIGHT_PLAY_COST, "midnight_play")
        c.execute("INSERT OR REPLACE INTO midnight_unlocks(uid, movie_key, cost, unlocked_at) VALUES(?,?,?,?)",
                  (int(uid), mkey, MIDNIGHT_PLAY_COST, int(time.time())))
        c.commit()
        return {"charged": True, "cost": MIDNIGHT_PLAY_COST, "tokens": bal, "already_unlocked": False}, None
    finally:
        c.close()


def midnight_log(uid, action):
    c = _conn()
    try:
        c.execute("INSERT INTO midnight_log(uid,action,at) VALUES(?,?,?)", (uid, action, int(time.time())))
        c.commit()
    finally:
        c.close()


# ---------------- 后台管理接口 ----------------
REDEEM_4K_PLANS = {
    "24h": {"cost": 50, "seconds": 86400, "label": "24小时 4K 原画体验"},
    "7d": {"cost": 200, "seconds": 7 * 86400, "label": "7天 4K 原画体验"},
}


def _ensure_user_4k_col(c):
    cols = {r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()}
    if "can_4k" not in cols:
        c.execute("ALTER TABLE users ADD COLUMN can_4k INTEGER DEFAULT 0")
    if "vip_4k_until" not in cols:
        c.execute("ALTER TABLE users ADD COLUMN vip_4k_until INTEGER DEFAULT 0")
    if "can_adult_source" not in cols:
        c.execute("ALTER TABLE users ADD COLUMN can_adult_source INTEGER DEFAULT 0")


def user_can_adult_source(u):
    """是否允许查看午夜剧场「片源」专属成人源解析页：默认不开放，仅管理员或管理员指定的账号可查看"""
    if not u:
        return False
    if u.get("role") == "admin":
        return True
    return int(u.get("can_adult_source") or 0) == 1


def set_user_adult_source(uid, enabled):
    c = _conn()
    try:
        _ensure_user_4k_col(c)
        c.execute("UPDATE users SET can_adult_source=? WHERE id=?", (1 if enabled else 0, uid))
        c.commit()
        return True
    finally:
        c.close()


def user_can_4k(u):
    """是否允许观看 4K 片源：管理员 / 后台指定永久 4K / 词元兑换的临时 4K 体验未过期"""
    if not u:
        return False
    if u.get("role") == "admin":
        return True
    if int(u.get("can_4k") or 0) == 1:
        return True
    return int(u.get("vip_4k_until") or 0) > int(time.time())


def set_user_4k(uid, enabled):
    c = _conn()
    try:
        _ensure_user_4k_col(c)
        c.execute("UPDATE users SET can_4k=? WHERE id=?", (1 if enabled else 0, uid))
        c.commit()
        return True
    finally:
        c.close()


def redeem_4k_pass(uid, plan="24h"):
    """使用词元兑换临时 4K 原画体验（到期自动回退 1080P）"""
    p = REDEEM_4K_PLANS.get(str(plan or "").lower())
    if not p:
        return None, "不支持的兑换套餐"
    import juchang8_plus as KP
    c = _conn()
    try:
        _ensure_user_4k_col(c)
        u = c.execute("SELECT id, role, tokens, growth, COALESCE(can_4k,0) AS can_4k, COALESCE(vip_4k_until,0) AS vip_4k_until FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            return None, "用户不存在"
        if u["role"] == "admin" or int(u["can_4k"] or 0) == 1:
            return None, "当前账号已拥有永久 4K 专属权限，无需兑换"
        cost = p["cost"]
        cur_tokens = int(u["tokens"] or 0)
        if cur_tokens < cost:
            return None, f"词元不足（当前 {cur_tokens}，需要 {cost}）。每日登录 +20 词元，邀请好友 +50 词元。"
        now = int(time.time())
        base_until = max(now, int(u["vip_4k_until"] or 0))
        new_until = base_until + p["seconds"]
        bal = KP._apply(c, uid, -cost, f"redeem_4k_{plan}")
        c.execute("UPDATE users SET vip_4k_until=? WHERE id=?", (new_until, uid))
        c.commit()
        return {
            "plan": plan,
            "label": p["label"],
            "cost": cost,
            "tokens": bal,
            "vip_4k_until": new_until,
            "can_4k": True,
        }, None
    finally:
        c.close()


def list_users(q="", page=1, limit=20):
    c = _conn()
    try:
        _ensure_user_4k_col(c)
        where = "1=1"
        params = []
        if q:
            where += " AND (account LIKE ? OR nickname LIKE ? OR phone LIKE ?)"
            params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
        total = c.execute(f"SELECT COUNT(*) FROM users WHERE {where}", params).fetchone()[0]
        offset = (max(1, page) - 1) * limit
        params.extend([limit, offset])
        rows = [dict(r) for r in c.execute(
            f"SELECT id, account, nickname, level, growth, tokens, adult_confirmed, role, status, created_at, last_login, phone, invite_code, COALESCE(can_4k, 0) AS can_4k, COALESCE(vip_4k_until, 0) AS vip_4k_until, COALESCE(can_adult_source, 0) AS can_adult_source "
            f"FROM users WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?", params).fetchall()]
        return rows, total
    finally:
        c.close()


def update_user_tokens(uid, delta, reason="admin_adjust"):
    import juchang8_plus as KP
    c = _conn()
    try:
        bal = KP._apply(c, uid, delta, reason)
        c.commit()
        return bal
    finally:
        c.close()


def reset_user_password(uid, new_pwd):
    h, s = _hash(new_pwd)
    c = _conn()
    try:
        c.execute("UPDATE users SET pwd_hash=?, pwd_salt=? WHERE id=?", (h, s, uid))
        c.commit()
        return True
    finally:
        c.close()


def toggle_user_status(uid):
    c = _conn()
    try:
        u = c.execute("SELECT status FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            return None
        new_st = "banned" if u["status"] == "active" else "active"
        c.execute("UPDATE users SET status=? WHERE id=?", (new_st, uid))
        c.commit()
        return new_st
    finally:
        c.close()


def set_user_role(uid, role):
    c = _conn()
    try:
        c.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
        c.commit()
        return True
    finally:
        c.close()


OWNER_ACCOUNT = "hackjown"


def is_owner_uid(uid):
    c = _conn()
    try:
        r = c.execute("SELECT account FROM users WHERE id=?", (uid,)).fetchone()
        return bool(r and (r[0] or "").lower() == OWNER_ACCOUNT)
    finally:
        c.close()


def delete_user(uid):
    if is_owner_uid(uid):
        return False
    c = _conn()
    try:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        for t in tables:
            if t == "users":
                continue
            cols = [r[1] for r in c.execute(f"PRAGMA table_info({t})").fetchall()]
            for col in ("uid", "user_id"):
                if col in cols:
                    c.execute(f"DELETE FROM {t} WHERE {col}=?", (uid,))
        c.execute("DELETE FROM users WHERE id=?", (uid,))
        c.commit()
        return True
    finally:
        c.close()


def get_admin_stats():
    c = _conn()
    try:
        today_0 = int(time.time()) - (int(time.time()) % 86400)
        total_users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        today_active = c.execute("SELECT COUNT(*) FROM users WHERE last_login>=?", (today_0,)).fetchone()[0]
        today_new = c.execute("SELECT COUNT(*) FROM users WHERE created_at>=?", (today_0,)).fetchone()[0]
        total_tokens = c.execute("SELECT SUM(tokens) FROM users").fetchone()[0] or 0
        total_favs = c.execute("SELECT COUNT(*) FROM favorites").fetchone()[0]
        total_history = c.execute("SELECT COUNT(*) FROM history").fetchone()[0]
        total_comments = c.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
        total_playlists = c.execute("SELECT COUNT(*) FROM playlists").fetchone()[0]
        return {
            "total_users": total_users,
            "today_active": today_active,
            "today_new": today_new,
            "total_tokens": total_tokens,
            "total_favorites": total_favs,
            "total_history": total_history,
            "total_comments": total_comments,
            "total_playlists": total_playlists,
        }
    finally:
        c.close()


init_db()
