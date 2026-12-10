import { r as o, j as n } from "./react-vendor-P5XnYvWb.js";

function VideoModal({ source, item, onClose }) {
  const videoRef = o.useRef(null);
  const hlsRef = o.useRef(null);
  const [lineIdx, setLineIdx] = o.useState(0);
  const [epIdx, setEpIdx] = o.useState(0);
  const [status, setStatus] = o.useState("正在加载视频流…");
  const [err, setErr] = o.useState("");

  const lines = item.lines || [];
  const curLine = lines[lineIdx] || lines[0] || { from: "默认线路", episodes: [] };
  const eps = curLine.episodes || [];
  const curEp = eps[epIdx] || eps[0];

  o.useEffect(() => {
    let cancelled = false;
    const destroyHls = () => {
      if (hlsRef.current) {
        try { hlsRef.current.destroy(); } catch {}
        hlsRef.current = null;
      }
    };
    const startPlay = async () => {
      if (!curEp || !videoRef.current) return;
      destroyHls();
      setErr("");
      setStatus("正在校验权限并解析视频流…");
      try {
        const pr = await fetch(`/api/midnight/sources/${source.id}/play`, {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ vod_id: item.vod_id }),
        });
        const pd = await pr.json().catch(() => ({}));
        if (!pr.ok || !pd.ok) {
          if (!cancelled) {
            setErr(pd.error || "无法播放该视频");
            setStatus("");
          }
          return;
        }
      } catch {
        if (!cancelled) {
          setErr("网络异常，请重试");
          setStatus("");
        }
        return;
      }
      if (cancelled || !videoRef.current) return;
      const srcUrl = curEp.proxy_url || curEp.url;
      const vidEl = videoRef.current;
      setStatus("正在缓冲播放…");

      if (curEp.kind === "m3u8") {
        try {
          const mod = await import("./hls-aCX8Obp0.js");
          const Hls = mod.default || mod.Hls;
          if (cancelled || !videoRef.current) return;
          if (Hls && Hls.isSupported()) {
            const hls = new Hls({ enableWorker: true, lowLatencyMode: false, maxBufferLength: 30 });
            hlsRef.current = hls;
            hls.loadSource(srcUrl);
            hls.attachMedia(vidEl);
            hls.on(Hls.Events.MANIFEST_PARSED, () => {
              if (!cancelled) {
                setStatus("");
                vidEl.play().catch(() => {});
              }
            });
            hls.on(Hls.Events.ERROR, (_, data) => {
              if (data && data.fatal && !cancelled) {
                if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
                  hls.startLoad();
                } else if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
                  hls.recoverMediaError();
                } else {
                  setErr("视频流加载失败，请尝试切换线路或其他影片");
                  setStatus("");
                }
              }
            });
            return;
          }
        } catch {}
      }
      vidEl.src = srcUrl;
      vidEl.oncanplay = () => { if (!cancelled) setStatus(""); };
      vidEl.onerror = () => { if (!cancelled) { setErr("视频播放失败，请尝试切换线路"); setStatus(""); } };
      vidEl.play().catch(() => {});
    };

    startPlay();
    return () => {
      cancelled = true;
      destroyHls();
    };
  }, [source.id, item.vod_id, lineIdx, epIdx]);

  return n.jsx("div", {
    onClick: (e) => { if (e.target === e.currentTarget) onClose(); },
    style: {
      position: "fixed", inset: 0, zIndex: 9999,
      background: "rgba(3, 8, 10, 0.88)", backdropFilter: "blur(8px)",
      display: "flex", alignItems: "center", justifyContent: "center", padding: "16px",
    },
    children: n.jsxs("div", {
      style: {
        width: "min(960px, 100%)", maxHeight: "92dvh", overflowY: "auto",
        background: "#0b1416", border: "1px solid rgba(52, 211, 153, 0.28)",
        borderRadius: "14px", padding: "16px", boxShadow: "0 24px 64px rgba(0,0,0,0.65)",
      },
      children: [
        n.jsxs("div", {
          style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", marginBottom: "12px" },
          children: [
            n.jsxs("div", {
              style: { minWidth: 0 },
              children: [
                n.jsx("div", {
                  style: { fontSize: "15px", fontWeight: 700, color: "#fff", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" },
                  children: item.title,
                }),
                n.jsx("div", {
                  style: { fontSize: "12px", color: "#9ee6c7", marginTop: "2px" },
                  children: `${source.name}${item.type_name ? " · " + item.type_name : ""}${item.remarks ? " · " + item.remarks : ""}`,
                }),
              ],
            }),
            n.jsx("button", {
              type: "button",
              onClick: onClose,
              style: {
                flexShrink: 0, padding: "6px 14px", borderRadius: "8px",
                background: "rgba(255,255,255,0.1)", color: "#fff", border: "none",
                fontSize: "13px", fontWeight: 700, cursor: "pointer",
              },
              children: "关闭",
            }),
          ],
        }),
        n.jsxs("div", {
          style: { position: "relative", width: "100%", aspectRatio: "16/9", background: "#000", borderRadius: "10px", overflow: "hidden" },
          children: [
            n.jsx("video", {
              ref: videoRef,
              controls: true,
              autoPlay: true,
              playsInline: true,
              style: { width: "100%", height: "100%", background: "#000", objectFit: "contain" },
            }),
            status && !err ? n.jsx("div", {
              style: {
                position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center",
                background: "rgba(0,0,0,0.45)", color: "#6ee7b7", fontSize: "14px", fontWeight: 600, pointerEvents: "none",
              },
              children: status,
            }) : null,
            err ? n.jsx("div", {
              style: {
                position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center",
                background: "rgba(0,0,0,0.75)", color: "#f87171", fontSize: "14px", fontWeight: 600, padding: "20px", textAlign: "center",
              },
              children: err,
            }) : null,
          ],
        }),
        lines.length > 1 ? n.jsxs("div", {
          style: { display: "flex", flexWrap: "wrap", gap: "8px", marginTop: "12px", alignItems: "center" },
          children: [
            n.jsx("span", { style: { fontSize: "12px", color: "#9ca3af" }, children: "线路：" }),
            lines.map((ln, idx) => n.jsx("button", {
              type: "button",
              onClick: () => { setLineIdx(idx); setEpIdx(0); },
              style: {
                padding: "4px 10px", borderRadius: "6px", fontSize: "12px", cursor: "pointer",
                border: idx === lineIdx ? "1px solid #34d399" : "1px solid rgba(255,255,255,0.12)",
                background: idx === lineIdx ? "rgba(16,185,129,0.22)" : "rgba(255,255,255,0.05)",
                color: idx === lineIdx ? "#6ee7b7" : "#d1d5db",
              },
              children: ln.from || `线路${idx + 1}`,
            }, idx)),
          ],
        }) : null,
        eps.length > 1 ? n.jsxs("div", {
          style: { display: "flex", flexWrap: "wrap", gap: "8px", marginTop: "10px", maxHeight: "120px", overflowY: "auto" },
          children: eps.map((ep, idx) => n.jsx("button", {
            type: "button",
            onClick: () => setEpIdx(idx),
            style: {
              padding: "4px 10px", borderRadius: "6px", fontSize: "12px", cursor: "pointer",
              border: idx === epIdx ? "1px solid #34d399" : "1px solid rgba(255,255,255,0.12)",
              background: idx === epIdx ? "rgba(16,185,129,0.22)" : "rgba(255,255,255,0.05)",
              color: idx === epIdx ? "#6ee7b7" : "#d1d5db",
            },
            children: ep.name || `第${idx + 1}集`,
          }, idx)),
        }) : null,
      ],
    }),
  });
}

export function MidnightSourcesView({ active, sources }) {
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
  const [playingItem, setPlayingItem] = o.useState(null);
  const [refreshTick, setRefreshTick] = o.useState(0);

  // 记住上次成功进入的成人源：下次打开「片源」直接进入已解析好的页面
  o.useEffect(() => {
    if (!active || selectedSource || !sources || !sources.length) return;
    try {
      const savedId = window.localStorage.getItem("juchang8_last_adult_src");
      if (savedId) {
        const hit = sources.find((s) => String(s.id) === String(savedId));
        if (hit) setSelectedSource(hit);
      }
    } catch {}
  }, [active, sources]);

  o.useEffect(() => {
    if (!selectedSource) return;
    let alive = true;
    setLoading(true);
    setError("");
    const qs = new URLSearchParams({ page: String(page) });
    if (activeQuery) qs.set("q", activeQuery);
    else if (activeCat) qs.set("t", activeCat);
    if (refreshTick > 0) qs.set("refresh", "1");
    fetch(`/api/midnight/sources/${selectedSource.id}/browse?${qs.toString()}`, { credentials: "include" })
      .then((r) => r.json())
      .then((d) => {
        if (!alive) return;
        if (d && Array.isArray(d.categories) && d.categories.length) {
          setCategories(d.categories);
        }
        if (d && d.ok) {
          setItems(d.items || []);
          setPageCount(d.pagecount || 1);
          setTotal(d.total || 0);
          if (!activeQuery && !activeCat && d.active_type_id) {
            setActiveCat(d.active_type_id);
          }
          try { window.localStorage.setItem("juchang8_last_adult_src", String(selectedSource.id)); } catch {}
        } else {
          setItems([]);
          setError((d && d.error) || "解析失败，请稍后重试");
        }
      })
      .catch(() => { if (alive) { setItems([]); setError("请求采集源超时或失败"); } })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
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

  if (!selectedSource) {
    return n.jsxs("div", {
      style: { width: "100%", maxWidth: "1100px", margin: "0 auto", padding: "72px 16px 48px" },
      children: [
        n.jsx("h2", { style: { fontSize: "20px", fontWeight: 800, color: "#fff", marginBottom: "6px" }, children: "🔞 午夜专属片源解析" }),
        n.jsx("p", { style: { fontSize: "13px", color: "var(--movie-text-muted, #9ca3af)", marginBottom: "20px" }, children: "选择一个已配置的成人采集源进入专属分类浏览、搜索与在线播放（解析一次后自动缓存，下次秒开）" }),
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
                  border: "1px solid rgba(52,211,153,0.28)", color: "#fff", transition: "transform 0.15s",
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
    });
  }

  return n.jsxs("div", {
    style: { width: "100%", maxWidth: "1280px", margin: "0 auto", padding: "68px 16px 48px" },
    children: [
      n.jsxs("div", {
        style: { display: "flex", flexWrap: "wrap", alignItems: "center", gap: "10px", marginBottom: "14px" },
        children: [
          n.jsx("button", {
            type: "button",
            onClick: () => { try { window.localStorage.removeItem("juchang8_last_adult_src"); } catch {} setSelectedSource(null); },
            style: {
              padding: "7px 14px", borderRadius: "8px", border: "1px solid rgba(255,255,255,0.16)",
              background: "rgba(255,255,255,0.06)", color: "#fff", fontSize: "13px", fontWeight: 600, cursor: "pointer",
            },
            children: "← 片源列表",
          }),
          sources.map((src) => n.jsx("button", {
            type: "button",
            onClick: () => enterSource(src),
            style: {
              padding: "7px 14px", borderRadius: "8px", fontSize: "13px", fontWeight: 700, cursor: "pointer",
              border: src.id === selectedSource.id ? "1px solid #34d399" : "1px solid rgba(255,255,255,0.12)",
              background: src.id === selectedSource.id ? "rgba(16,185,129,0.25)" : "rgba(255,255,255,0.04)",
              color: src.id === selectedSource.id ? "#6ee7b7" : "#d1d5db",
            },
            children: src.name,
          }, src.id)),
          n.jsx("button", {
            type: "button",
            onClick: () => setRefreshTick((x) => x + 1),
            style: {
              marginLeft: "auto", padding: "7px 12px", borderRadius: "8px", border: "1px solid rgba(255,255,255,0.16)",
              background: "rgba(255,255,255,0.06)", color: "#9ee6c7", fontSize: "12px", fontWeight: 600, cursor: "pointer",
            },
            children: "🔄 重新解析",
          }),
        ],
      }),
      n.jsxs("form", {
        onSubmit: (e) => { e.preventDefault(); setActiveCat(""); setPage(1); setActiveQuery(queryInput.trim()); },
        style: { display: "flex", gap: "8px", marginBottom: "12px" },
        children: [
          n.jsx("input", {
            type: "text",
            value: queryInput,
            onChange: (e) => setQueryInput(e.target.value),
            placeholder: `在「${selectedSource.name}」中搜索片名、演员或番号…`,
            style: {
              flex: 1, height: "40px", padding: "0 14px", borderRadius: "10px",
              border: "1px solid rgba(52,211,153,0.35)", background: "rgba(0,0,0,0.35)", color: "#fff", fontSize: "14px", outline: "none",
            },
          }),
          n.jsx("button", {
            type: "submit",
            style: {
              padding: "0 20px", height: "40px", borderRadius: "10px", border: "none",
              background: "#10b981", color: "#042116", fontSize: "14px", fontWeight: 800, cursor: "pointer",
            },
            children: "搜索",
          }),
          activeQuery ? n.jsx("button", {
            type: "button",
            onClick: () => { setQueryInput(""); setActiveQuery(""); setPage(1); },
            style: {
              padding: "0 14px", height: "40px", borderRadius: "10px", border: "1px solid rgba(255,255,255,0.16)",
              background: "rgba(255,255,255,0.06)", color: "#d1d5db", fontSize: "13px", cursor: "pointer",
            },
            children: "清空",
          }) : null,
        ],
      }),
      categories.length > 0 ? n.jsxs("div", {
        style: { display: "flex", flexWrap: "wrap", gap: "8px", marginBottom: "16px" },
        children: categories.map((c) => n.jsx("button", {
          type: "button",
          onClick: () => { setActiveCat(c.type_id); setActiveQuery(""); setQueryInput(""); setPage(1); setRefreshTick(0); },
          style: {
            padding: "5px 12px", borderRadius: "8px", fontSize: "12px", fontWeight: activeCat === c.type_id ? 700 : 500, cursor: "pointer",
            border: activeCat === c.type_id && !activeQuery ? "1px solid #34d399" : "1px solid rgba(255,255,255,0.12)",
            background: activeCat === c.type_id && !activeQuery ? "#10b981" : "rgba(255,255,255,0.05)",
            color: activeCat === c.type_id && !activeQuery ? "#031b12" : "#d1d5db",
          },
          children: c.type_name,
        }, c.type_id)),
      }) : null,
      loading ? n.jsx("div", {
        style: { padding: "48px", textAlign: "center", color: "#6ee7b7", fontSize: "14px" },
        children: `正在解析「${selectedSource.name}」片源…`,
      }) : error ? n.jsx("div", {
        style: { padding: "36px", textAlign: "center", borderRadius: "12px", border: "1px solid rgba(248,113,113,0.3)", background: "rgba(248,113,113,0.08)", color: "#fca5a5", fontSize: "14px" },
        children: error,
      }) : items.length === 0 ? n.jsx("div", {
        style: { padding: "48px", textAlign: "center", color: "#9ca3af", fontSize: "14px" },
        children: "暂无匹配影片，请更换关键词或分类试试。",
      }) : n.jsxs(n.Fragment, {
        children: [
          n.jsx("div", {
            style: { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(168px, 1fr))", gap: "12px" },
            children: items.map((it) => n.jsxs("button", {
              type: "button",
              onClick: () => setPlayingItem(it),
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
                        background: "rgba(16,185,129,0.85)", color: "#031b12", fontSize: "11px", fontWeight: 800,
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
                      children: [it.year, it.type_name, selectedSource.name].filter(Boolean).join(" · "),
                    }),
                  ],
                }),
              ],
            }, `${selectedSource.id}_${it.vod_id}`)),
          }),
          n.jsxs("div", {
            style: { display: "flex", alignItems: "center", justifyContent: "center", gap: "14px", marginTop: "24px" },
            children: [
              n.jsx("button", {
                type: "button",
                disabled: page <= 1,
                onClick: () => setPage((p) => Math.max(1, p - 1)),
                style: {
                  padding: "8px 16px", borderRadius: "8px", border: "1px solid rgba(255,255,255,0.16)",
                  background: "rgba(255,255,255,0.06)", color: page <= 1 ? "#6b7280" : "#fff",
                  cursor: page <= 1 ? "not-allowed" : "pointer", fontSize: "13px", fontWeight: 600,
                },
                children: "上一页",
              }),
              n.jsx("span", {
                style: { fontSize: "13px", color: "#9ee6c7" },
                children: `第 ${page} / ${pageCount} 页（共 ${total} 部）`,
              }),
              n.jsx("button", {
                type: "button",
                disabled: page >= pageCount,
                onClick: () => setPage((p) => p + 1),
                style: {
                  padding: "8px 16px", borderRadius: "8px", border: "1px solid rgba(255,255,255,0.16)",
                  background: "rgba(255,255,255,0.06)", color: page >= pageCount ? "#6b7280" : "#fff",
                  cursor: page >= pageCount ? "not-allowed" : "pointer", fontSize: "13px", fontWeight: 600,
                },
                children: "下一页",
              }),
            ],
          }),
        ],
      }),
      playingItem ? n.jsx(VideoModal, {
        source: selectedSource,
        item: playingItem,
        onClose: () => setPlayingItem(null),
      }) : null,
    ],
  });
}
