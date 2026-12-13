import { r as o, j as n } from "./react-vendor-P5XnYvWb.js";

export function MidnightSourcesView({ active, sources }) {
  const scrollRef = o.useRef(null);
  const skipCatFetchRef = o.useRef(false);
  const pendingScrollRef = o.useRef(0);
  const restoredStateRef = o.useRef(false);
  const [selectedSource, setSelectedSource] = o.useState(null);
  const [categories, setCategories] = o.useState([]);
  const [activeCat, setActiveCat] = o.useState("");
  const [queryInput, setQueryInput] = o.useState("");
  const [activeQuery, setActiveQuery] = o.useState("");
  const [page, setPage] = o.useState(1);
  const [pageCount, setPageCount] = o.useState(1);
  const [total, setTotal] = o.useState(0);
  const [items, setItems] = o.useState([]);
  const [loading, setLoading] = o.useState(false);
  const [error, setError] = o.useState("");
  const [refreshTick, setRefreshTick] = o.useState(0);
  const [jumpInput, setJumpInput] = o.useState("");
  const [catsExpanded, setCatsExpanded] = o.useState(false);

  // 记住上次进入的成人源、分类、页码、搜索词与滚动位置：播放后点击后退直接回到刚才浏览的精准位置
  o.useEffect(() => {
    if (!active || selectedSource || !sources || !sources.length) return;
    try {
      let st = null;
      const raw = window.sessionStorage.getItem("j8_midnight_src_state");
      if (raw) st = JSON.parse(raw);
      const savedId = (st && st.sourceId) || window.localStorage.getItem("juchang8_last_adult_src");
      if (savedId) {
        const hit = sources.find((s) => String(s.id) === String(savedId));
        if (hit) {
          if (st && String(st.sourceId) === String(hit.id) && !restoredStateRef.current) {
            restoredStateRef.current = true;
            if (st.activeCat) setActiveCat(String(st.activeCat));
            if (st.activeQuery) {
              setActiveQuery(String(st.activeQuery));
              setQueryInput(String(st.activeQuery));
            }
            if (st.page && Number(st.page) > 1) setPage(Number(st.page));
            if (st.scrollTop && Number(st.scrollTop) > 0) pendingScrollRef.current = Number(st.scrollTop);
          }
          setSelectedSource(hit);
        }
      }
    } catch {}
  }, [active, sources]);

  o.useEffect(() => {
    if (!selectedSource) return;
    if (skipCatFetchRef.current) {
      skipCatFetchRef.current = false;
      return;
    }
    let alive = true;
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 22000);
    setLoading(true);
    setError("");
    const qs = new URLSearchParams({ page: String(page) });
    if (activeQuery) qs.set("q", activeQuery);
    else if (activeCat) qs.set("t", activeCat);
    if (refreshTick > 0) qs.set("refresh", "1");
    fetch(`/api/midnight/sources/${selectedSource.id}/browse?${qs.toString()}`, { credentials: "include", signal: ctrl.signal })
      .then((r) => r.json())
      .then((d) => {
        if (!alive) return;
        if (d && Array.isArray(d.categories) && d.categories.length) {
          setCategories(d.categories);
        }
        if (d && d.ok) {
          setItems(d.items || []);
          setPageCount(Math.max(1, Number(d.pagecount || 1)));
          setTotal(Number(d.total || 0));
          if (!activeQuery && !activeCat && d.active_type_id) {
            skipCatFetchRef.current = true;
            setActiveCat(d.active_type_id);
          }
          try {
            window.localStorage.setItem("juchang8_last_adult_src", String(selectedSource.id));
            window.sessionStorage.setItem("j8_midnight_src_state", JSON.stringify({
              sourceId: selectedSource.id,
              activeCat: (!activeQuery && !activeCat && d.active_type_id) ? d.active_type_id : activeCat,
              activeQuery,
              page,
              scrollTop: pendingScrollRef.current || 0,
            }));
          } catch {}
          if (scrollRef.current) {
            const targetTop = pendingScrollRef.current || 0;
            pendingScrollRef.current = 0;
            if (targetTop > 0) {
              window.requestAnimationFrame(() => {
                if (scrollRef.current) scrollRef.current.scrollTo({ top: targetTop, behavior: "auto" });
              });
            } else {
              scrollRef.current.scrollTo({ top: 0, behavior: "smooth" });
            }
          }
        } else {
          setItems([]);
          setError((d && d.error) || "解析失败，请稍后重试");
        }
      })
      .catch((e) => {
        if (alive) {
          setError(e && e.name === "AbortError" ? "采集源响应超时（超过 22 秒），请点击重试或切换其他源" : "请求采集源超时或失败");
        }
      })
      .finally(() => { window.clearTimeout(timer); if (alive) setLoading(false); });
    return () => { alive = false; window.clearTimeout(timer); ctrl.abort(); };
  }, [selectedSource && selectedSource.id, activeCat, activeQuery, page, refreshTick]);

  if (!active) return null;

  const enterSource = (src) => {
    setSelectedSource(src);
    setCategories([]);
    setActiveCat("");
    setQueryInput("");
    setActiveQuery("");
    setPage(1);
    setItems([]);
    setError("");
    setRefreshTick(0);
  };

  const goPage = (p) => {
    const target = Math.max(1, Math.min(pageCount || 1, Number(p) || 1));
    setPage(target);
    setRefreshTick(0);
  };

  const openNativePlayer = (it) => {
    try {
      window.sessionStorage.setItem("j8_midnight_tab", "sources");
      window.sessionStorage.setItem("j8_midnight_src_state", JSON.stringify({
        sourceId: selectedSource.id,
        activeCat,
        activeQuery,
        page,
        scrollTop: scrollRef.current ? scrollRef.current.scrollTop : 0,
      }));
    } catch {}
    const vid = `col_adult_${selectedSource.id}_${it.vod_id}`;
    window.location.href = `/player/${encodeURIComponent(vid)}?from=${encodeURIComponent("/midnight-theater?tab=sources")}`;
  };

  const scrollWrapStyle = {
    width: "100%",
    height: "100%",
    overflowY: "auto",
    WebkitOverflowScrolling: "touch",
    overscrollBehavior: "contain",
  };

  if (!selectedSource) {
    return n.jsx("div", {
      ref: scrollRef,
      style: scrollWrapStyle,
      children: n.jsxs("div", {
        style: {
          width: "100%",
          maxWidth: "1100px",
          margin: "0 auto",
          paddingTop: "calc(env(safe-area-inset-top, 0px) + 74px)",
          paddingBottom: "calc(env(safe-area-inset-bottom, 0px) + 84px)",
          paddingLeft: "14px",
          paddingRight: "14px",
        },
        children: [
          n.jsx("h2", { style: { fontSize: "20px", fontWeight: 800, color: "#fff", marginBottom: "6px" }, children: "🔞 午夜专属片源解析" }),
          n.jsx("p", { style: { fontSize: "13px", color: "var(--movie-text-muted, #9ca3af)", marginBottom: "20px" }, children: "选择一个已配置的成人采集源进入专属分类浏览、搜索与原生去广告播放（解析一次后自动缓存，下次秒开）" }),
          !sources || sources.length === 0
            ? n.jsx("div", {
                style: { padding: "40px", textAlign: "center", borderRadius: "12px", border: "1px solid rgba(255,255,255,0.1)", color: "#9ca3af" },
                children: "暂未配置任何午夜剧场成人采集源，请在后台管理「采集源管理」中添加并勾选「午夜剧场」。",
              })
            : n.jsx("div", {
                style: { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(240px, 1fr))", gap: "14px" },
                children: sources.map((src) => n.jsxs("button", {
                  type: "button",
                  onClick: () => enterSource(src),
                  style: {
                    textAlign: "left", padding: "18px", borderRadius: "12px", cursor: "pointer",
                    background: "linear-gradient(145deg, rgba(16,185,129,0.12), rgba(15,23,28,0.92))",
                    border: "1px solid rgba(52,211,153,0.28)", color: "#fff",
                  },
                  children: [
                    n.jsxs("div", {
                      style: { display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: "10px" },
                      children: [
                        n.jsx("span", { style: { fontSize: "16px", fontWeight: 800 }, children: src.name }),
                        n.jsx("span", {
                          style: { fontSize: "11px", padding: "2px 8px", borderRadius: "999px", background: "rgba(236,72,153,0.2)", color: "#f472b6", fontWeight: 700 },
                          children: "专属源",
                        }),
                      ],
                    }),
                    n.jsx("div", {
                      style: { fontSize: "12px", color: "#9ee6c7" },
                      children: src.latency_ms > 0 ? `测速延迟：${src.latency_ms} ms · 点击进入解析 →` : "点击进入专属解析页面 →",
                    }),
                  ],
                }, src.id)),
              }),
        ],
      }),
    });
  }

  return n.jsx("div", {
    ref: scrollRef,
    style: scrollWrapStyle,
    children: n.jsxs("div", {
      style: {
        width: "100%",
        maxWidth: "1280px",
        margin: "0 auto",
        paddingTop: "calc(env(safe-area-inset-top, 0px) + 74px)",
        paddingBottom: "calc(env(safe-area-inset-bottom, 0px) + 84px)",
        paddingLeft: "14px",
        paddingRight: "14px",
      },
      children: [
        n.jsxs("div", {
          style: {
            display: "flex", alignItems: "center", gap: "8px", marginBottom: "10px",
            overflowX: "auto", WebkitOverflowScrolling: "touch", scrollbarWidth: "none", paddingBottom: "2px",
          },
          children: [
            n.jsx("button", {
              type: "button",
              onClick: () => { try { window.localStorage.removeItem("juchang8_last_adult_src"); window.sessionStorage.removeItem("j8_midnight_src_state"); } catch {} setSelectedSource(null); },
              style: {
                flexShrink: 0, padding: "6px 11px", borderRadius: "999px", border: "1px solid rgba(255,255,255,0.16)",
                background: "rgba(255,255,255,0.07)", color: "#e5e7eb", fontSize: "12px", fontWeight: 600, cursor: "pointer",
              },
              children: "← 全部片源",
            }),
            sources.map((src) => n.jsx("button", {
              type: "button",
              onClick: () => enterSource(src),
              style: {
                flexShrink: 0, padding: "6px 13px", borderRadius: "999px", fontSize: "12px", fontWeight: 700, cursor: "pointer",
                border: src.id === selectedSource.id ? "1px solid #34d399" : "1px solid rgba(255,255,255,0.12)",
                background: src.id === selectedSource.id ? "rgba(16,185,129,0.24)" : "rgba(255,255,255,0.05)",
                color: src.id === selectedSource.id ? "#6ee7b7" : "#d1d5db",
              },
              children: src.name,
            }, src.id)),
            n.jsx("button", {
              type: "button",
              onClick: () => setRefreshTick((x) => x + 1),
              style: {
                flexShrink: 0, marginLeft: "auto", padding: "6px 11px", borderRadius: "999px",
                border: "1px solid rgba(255,255,255,0.14)", background: "rgba(255,255,255,0.06)",
                color: "#9ee6c7", fontSize: "12px", fontWeight: 600, cursor: "pointer",
              },
              children: "↻ 刷新",
            }),
          ],
        }),
        n.jsxs("form", {
          onSubmit: (e) => { e.preventDefault(); setActiveCat(""); setPage(1); setRefreshTick(0); setActiveQuery(queryInput.trim()); },
          style: { display: "flex", gap: "8px", marginBottom: "10px" },
          children: [
            n.jsx("input", {
              type: "text",
              value: queryInput,
              onChange: (e) => setQueryInput(e.target.value),
              placeholder: `在「${selectedSource.name}」中搜索片名、演员或番号…`,
              style: {
                flex: 1, minWidth: 0, height: "38px", padding: "0 14px", borderRadius: "10px",
                border: "1px solid rgba(52,211,153,0.32)", background: "rgba(0,0,0,0.35)", color: "#fff", fontSize: "13px", outline: "none",
              },
            }),
            n.jsx("button", {
              type: "submit",
              style: {
                flexShrink: 0, padding: "0 16px", height: "38px", borderRadius: "10px", border: "none",
                background: "#10b981", color: "#042116", fontSize: "13px", fontWeight: 800, cursor: "pointer",
              },
              children: "搜索",
            }),
            activeQuery ? n.jsx("button", {
              type: "button",
              onClick: () => { setQueryInput(""); setActiveQuery(""); setPage(1); setRefreshTick(0); },
              style: {
                flexShrink: 0, padding: "0 12px", height: "38px", borderRadius: "10px", border: "1px solid rgba(255,255,255,0.16)",
                background: "rgba(255,255,255,0.06)", color: "#d1d5db", fontSize: "12px", cursor: "pointer",
              },
              children: "清空",
            }) : null,
          ],
        }),
        categories.length > 0 ? n.jsxs("div", {
          style: { marginBottom: "12px" },
          children: [
            n.jsxs("div", {
              style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "8px", marginBottom: "8px" },
              children: [
                n.jsx("span", {
                  style: { fontSize: "11px", color: "#9ee6c7", opacity: 0.9, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" },
                  children: total > 0 ? `共 ${total.toLocaleString()} 部 · 第 ${page}/${pageCount} 页 · 智能去广告` : "智能去广告已开启",
                }),
                categories.length > 6 ? n.jsx("button", {
                  type: "button",
                  onClick: () => setCatsExpanded((v) => !v),
                  style: {
                    flexShrink: 0, padding: "2px 8px", borderRadius: "999px", border: "1px solid rgba(255,255,255,0.14)",
                    background: "rgba(255,255,255,0.06)", color: "#9ee6c7", fontSize: "11px", fontWeight: 600, cursor: "pointer",
                  },
                  children: catsExpanded ? "收起分类 ▴" : `全部分类 (${categories.length}) ▾`,
                }) : null,
              ],
            }),
            n.jsx("div", {
              style: catsExpanded
                ? { display: "flex", flexWrap: "wrap", gap: "6px" }
                : {
                    display: "flex", flexWrap: "nowrap", gap: "6px",
                    overflowX: "auto", WebkitOverflowScrolling: "touch", scrollbarWidth: "none", paddingBottom: "2px",
                  },
              children: categories.map((c) => n.jsx("button", {
                type: "button",
                onClick: () => { setActiveCat(c.type_id); setActiveQuery(""); setQueryInput(""); setPage(1); setRefreshTick(0); },
                style: {
                  flexShrink: 0, padding: "5px 11px", borderRadius: "999px", fontSize: "12px",
                  fontWeight: activeCat === c.type_id && !activeQuery ? 700 : 500, cursor: "pointer", whiteSpace: "nowrap",
                  border: activeCat === c.type_id && !activeQuery ? "1px solid #34d399" : "1px solid rgba(255,255,255,0.12)",
                  background: activeCat === c.type_id && !activeQuery ? "#10b981" : "rgba(255,255,255,0.05)",
                  color: activeCat === c.type_id && !activeQuery ? "#031b12" : "#d1d5db",
                },
                children: c.type_name,
              }, c.type_id)),
            }),
          ],
        }) : null,
        loading ? n.jsx("div", {
          style: { padding: "48px", textAlign: "center", color: "#6ee7b7", fontSize: "14px" },
          children: `正在解析「${selectedSource.name}」第 ${page} 页片源…`,
        }) : error ? n.jsx("div", {
          style: { padding: "36px", textAlign: "center", borderRadius: "12px", border: "1px solid rgba(248,113,113,0.3)", background: "rgba(248,113,113,0.08)", color: "#fca5a5", fontSize: "14px" },
          children: error,
        }) : items.length === 0 ? n.jsx("div", {
          style: { padding: "48px", textAlign: "center", color: "#9ca3af", fontSize: "14px" },
          children: "暂无匹配影片，请更换关键词或分类试试。",
        }) : n.jsxs(n.Fragment, {
          children: [
            n.jsx("div", {
              style: { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))", gap: "10px" },
              children: items.map((it) => n.jsxs("button", {
                type: "button",
                onClick: () => openNativePlayer(it),
                style: {
                  position: "relative", display: "flex", flexDirection: "column", padding: 0, textAlign: "left",
                  borderRadius: "10px", overflow: "hidden", cursor: "pointer",
                  border: "1px solid rgba(255,255,255,0.1)", background: "#0b1416",
                },
                children: [
                  n.jsxs("div", {
                    style: { position: "relative", width: "100%", aspectRatio: "2/3", background: "#111a1d", overflow: "hidden" },
                    children: [
                      it.poster ? n.jsx("img", {
                        src: it.poster, alt: it.title, loading: "lazy",
                        style: { width: "100%", height: "100%", objectFit: "cover", display: "block" },
                      }) : null,
                      it.remarks ? n.jsx("span", {
                        style: {
                          position: "absolute", top: "6px", left: "6px", padding: "2px 6px", borderRadius: "4px",
                          background: "rgba(0,0,0,0.72)", color: "#fff", fontSize: "11px", fontWeight: 700,
                        },
                        children: it.remarks,
                      }) : null,
                      n.jsx("span", {
                        style: {
                          position: "absolute", bottom: "6px", right: "6px", padding: "2px 6px", borderRadius: "4px",
                          background: "rgba(16,185,129,0.88)", color: "#031b12", fontSize: "11px", fontWeight: 800,
                        },
                        children: "▶ 播放",
                      }),
                    ],
                  }),
                  n.jsxs("div", {
                    style: { padding: "8px 10px" },
                    children: [
                      n.jsx("div", {
                        style: {
                          fontSize: "13px", fontWeight: 700, color: "#fff", lineHeight: "1.35",
                          display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflow: "hidden",
                        },
                        children: it.title,
                      }),
                      n.jsx("div", {
                        style: { fontSize: "11px", color: "#9ca3af", marginTop: "4px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" },
                        children: [it.year && it.year !== "0" ? it.year : "", it.type_name, selectedSource.name].filter(Boolean).join(" · "),
                      }),
                    ],
                  }),
                ],
              }, `${selectedSource.id}_${it.vod_id}`)),
            }),
            n.jsxs("div", {
              style: { display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "center", gap: "10px", marginTop: "28px", paddingBottom: "24px" },
              children: [
                n.jsx("button", {
                  type: "button",
                  disabled: page <= 1,
                  onClick: () => goPage(1),
                  style: {
                    padding: "8px 12px", borderRadius: "8px", border: "1px solid rgba(255,255,255,0.16)",
                    background: "rgba(255,255,255,0.06)", color: page <= 1 ? "#6b7280" : "#fff",
                    cursor: page <= 1 ? "not-allowed" : "pointer", fontSize: "13px",
                  },
                  children: "首页",
                }),
                n.jsx("button", {
                  type: "button",
                  disabled: page <= 1,
                  onClick: () => goPage(page - 1),
                  style: {
                    padding: "8px 16px", borderRadius: "8px", border: "1px solid rgba(255,255,255,0.16)",
                    background: "rgba(255,255,255,0.06)", color: page <= 1 ? "#6b7280" : "#fff",
                    cursor: page <= 1 ? "not-allowed" : "pointer", fontSize: "13px", fontWeight: 700,
                  },
                  children: "上一页",
                }),
                n.jsx("span", {
                  style: { fontSize: "13px", color: "#9ee6c7", fontWeight: 600 },
                  children: `第 ${page} / ${pageCount} 页（每页 ${items.length} 部，共 ${total.toLocaleString()} 部）`,
                }),
                n.jsx("button", {
                  type: "button",
                  disabled: page >= pageCount,
                  onClick: () => goPage(page + 1),
                  style: {
                    padding: "8px 16px", borderRadius: "8px", border: "1px solid rgba(255,255,255,0.16)",
                    background: "rgba(255,255,255,0.06)", color: page >= pageCount ? "#6b7280" : "#fff",
                    cursor: page >= pageCount ? "not-allowed" : "pointer", fontSize: "13px", fontWeight: 700,
                  },
                  children: "下一页",
                }),
                n.jsx("button", {
                  type: "button",
                  disabled: page >= pageCount,
                  onClick: () => goPage(pageCount),
                  style: {
                    padding: "8px 12px", borderRadius: "8px", border: "1px solid rgba(255,255,255,0.16)",
                    background: "rgba(255,255,255,0.06)", color: page >= pageCount ? "#6b7280" : "#fff",
                    cursor: page >= pageCount ? "not-allowed" : "pointer", fontSize: "13px",
                  },
                  children: "末页",
                }),
                pageCount > 1 ? n.jsxs("form", {
                  onSubmit: (e) => { e.preventDefault(); if (jumpInput) { goPage(jumpInput); setJumpInput(""); } },
                  style: { display: "inline-flex", alignItems: "center", gap: "6px", marginLeft: "6px" },
                  children: [
                    n.jsx("input", {
                      type: "number",
                      min: 1,
                      max: pageCount,
                      value: jumpInput,
                      onChange: (e) => setJumpInput(e.target.value),
                      placeholder: "页码",
                      style: {
                        width: "64px", height: "34px", padding: "0 8px", borderRadius: "8px",
                        border: "1px solid rgba(255,255,255,0.18)", background: "rgba(0,0,0,0.35)", color: "#fff", fontSize: "13px",
                      },
                    }),
                    n.jsx("button", {
                      type: "submit",
                      style: {
                        height: "34px", padding: "0 12px", borderRadius: "8px", border: "none",
                        background: "#10b981", color: "#031b12", fontSize: "12px", fontWeight: 800, cursor: "pointer",
                      },
                      children: "跳转",
                    }),
                  ],
                }) : null,
              ],
            }),
          ],
        }),
      ],
    }),
  });
}
