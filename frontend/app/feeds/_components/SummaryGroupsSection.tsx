"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useToast } from "@/components/Toast";
import { ApiErrorPanel } from "@/components/states";
import { ApiError, api } from "@/lib/api/client";
import type {
  Feed,
  FeedConflict,
  FeedGroup,
  SummaryGroup,
} from "@/lib/api/types";
import {
  COLLAPSED_STORAGE_KEY,
  OTHER_KEY,
  groupFeeds,
  otherFeeds,
  ownerOf,
  parseCollapsed,
  sortSummaryGroups,
} from "@/lib/summary-groups";
import { MoreIcon } from "./FeedRow";

const FAILED =
  "サマリ用グループの操作に失敗しました。時間をおいて再試行してください。";
const NAME_EMPTY = "グループ名を入力してください。";
const NAME_DUPLICATE = "同じ名前のサマリ用グループがすでにあります。";

type Modal =
  | { type: "name"; id: number | null; name: string; err: string }
  | { type: "delete"; group: SummaryGroup }
  | {
      type: "members";
      group: SummaryGroup;
      fg: number[];
      f: number[];
      conflicts: FeedConflict[] | null;
    };

type Props = {
  feeds: Feed[];
  feedGroups: FeedGroup[];
  /** 登録内容が変わったとき（フィード画面側の再読み込み用） */
  onChanged?: () => void;
};

function namesOf(feeds: Feed[]): string {
  if (feeds.length === 0) return "フィードなし";
  const head = feeds
    .slice(0, 2)
    .map((f) => f.name)
    .join("、");
  return feeds.length > 2 ? `${head} ほか${feeds.length - 2}件` : head;
}

/** 購読フィード画面の「サマリ用グループ」管理。グループごとのサマリに使うフィードを登録する */
export function SummaryGroupsSection({ feeds, feedGroups }: Props) {
  const toast = useToast();
  const [groups, setGroups] = useState<SummaryGroup[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [menu, setMenu] = useState<string | null>(null);
  const [modal, setModal] = useState<Modal | null>(null);
  const [busy, setBusy] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const load = useCallback(async () => {
    try {
      setGroups(await api.listSummaryGroups());
      setLoadError(false);
    } catch {
      setLoadError(true);
    }
  }, []);

  useEffect(() => {
    void load();
    try {
      setCollapsed(parseCollapsed(localStorage.getItem(COLLAPSED_STORAGE_KEY)));
    } catch {
      // ストレージが使えない場合はすべて展開
    }
  }, [load]);

  useEffect(() => {
    if (menu === null) return;
    const onDown = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenu(null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenu(null);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [menu]);

  const toggleCollapsed = (key: string) =>
    setCollapsed((cur) => {
      const next = new Set(cur);
      if (!next.delete(key)) next.add(key);
      try {
        localStorage.setItem(
          COLLAPSED_STORAGE_KEY,
          JSON.stringify([...next].sort()),
        );
      } catch {
        // 保存できなくても表示は切り替える
      }
      return next;
    });

  const list = groups ?? [];
  const sorted = sortSummaryGroups(list);
  const fgName = (id: number) =>
    feedGroups.find((g) => g.id === id)?.name ?? "";
  const fgFeeds = (id: number) => feeds.filter((f) => f.group_id === id);

  const replaceGroup = (g: SummaryGroup) =>
    setGroups((cur) => (cur ?? []).map((x) => (x.id === g.id ? g : x)));

  // 登録内容を置き換える。失敗時は null（トーストは呼び出し側）
  const putMembers = async (
    g: SummaryGroup,
    fg: number[],
    f: number[],
  ): Promise<SummaryGroup | FeedConflict[] | null> => {
    try {
      const res = await api.setSummaryGroupMembers(g.id, {
        feed_group_ids: fg,
        feed_ids: f,
      });
      replaceGroup(res);
      return res;
    } catch (err) {
      if (err instanceof ApiError && err.code === "feed_conflict") {
        return err.conflicts ?? [];
      }
      return null;
    }
  };

  const removeMember = async (
    g: SummaryGroup,
    kind: "group" | "feed",
    id: number,
    name: string,
  ) => {
    const fg =
      kind === "group"
        ? g.feed_group_ids.filter((x) => x !== id)
        : g.feed_group_ids;
    const f = kind === "feed" ? g.feed_ids.filter((x) => x !== id) : g.feed_ids;
    const res = await putMembers(g, fg, f);
    if (!res || Array.isArray(res)) {
      toast(FAILED, "error");
      return;
    }
    toast(`「${name}」を「${g.name}」から解除しました`, "info", {
      label: "元に戻す",
      onClick: () => {
        void putMembers(g, g.feed_group_ids, g.feed_ids).then((r) => {
          if (!r || Array.isArray(r)) toast(FAILED, "error");
        });
      },
    });
  };

  const submitName = async (m: Extract<Modal, { type: "name" }>) => {
    const name = m.name.trim();
    if (!name) {
      setModal({ ...m, err: NAME_EMPTY });
      return;
    }
    if (
      list.some(
        (g) =>
          g.id !== m.id && g.name.trim().toLowerCase() === name.toLowerCase(),
      )
    ) {
      setModal({ ...m, err: NAME_DUPLICATE });
      return;
    }
    setBusy(true);
    try {
      if (m.id === null) {
        const g = await api.createSummaryGroup(name);
        setGroups((cur) => [...(cur ?? []), g]);
        toast(`サマリ用グループ「${name}」を作成しました`, "success");
      } else {
        replaceGroup(await api.renameSummaryGroup(m.id, name));
        toast("グループ名を変更しました", "success");
      }
      setModal(null);
    } catch (err) {
      if (err instanceof ApiError && err.code === "duplicate_name")
        setModal({ ...m, err: NAME_DUPLICATE });
      else if (err instanceof ApiError && err.code === "invalid_name")
        setModal({ ...m, err: NAME_EMPTY });
      else toast(FAILED, "error");
    } finally {
      setBusy(false);
    }
  };

  const submitDelete = async (g: SummaryGroup) => {
    setBusy(true);
    try {
      await api.deleteSummaryGroup(g.id);
      setGroups((cur) => (cur ?? []).filter((x) => x.id !== g.id));
      setModal(null);
      toast(`サマリ用グループ「${g.name}」を削除しました`, "success");
    } catch {
      toast(FAILED, "error");
    } finally {
      setBusy(false);
    }
  };

  const submitMembers = async (m: Extract<Modal, { type: "members" }>) => {
    setBusy(true);
    setModal({ ...m, conflicts: null });
    // フィードグループ経由で登録されるフィードは、単体の登録から外す
    const fIds = m.f.filter((id) => {
      const gid = feeds.find((f) => f.id === id)?.group_id;
      return !(gid != null && m.fg.includes(gid));
    });
    const res = await putMembers(m.group, m.fg, fIds);
    setBusy(false);
    if (res === null) {
      toast(FAILED, "error");
    } else if (Array.isArray(res)) {
      setModal({ ...m, conflicts: res });
    } else {
      setModal(null);
      toast(`「${m.group.name}」の登録フィードを更新しました`, "success");
    }
  };

  const section = (g: SummaryGroup | null) => {
    const key = g ? String(g.id) : OTHER_KEY;
    const name = g ? g.name : "その他";
    const members = g ? groupFeeds(g, feeds) : otherFeeds(list, feeds);
    const expanded = !collapsed.has(key);
    const menuKey = `sg:${key}`;
    const rows = g
      ? [
          ...[...g.feed_group_ids]
            .filter((id) => feedGroups.some((x) => x.id === id))
            .sort((a, b) => fgName(a).localeCompare(fgName(b), "ja"))
            .map((id) => ({
              isGroup: true,
              key: `g${id}`,
              name: fgName(id),
              meta: `${fgFeeds(id).length}件: ${namesOf(fgFeeds(id))}`,
              remove: () => void removeMember(g, "group", id, fgName(id)),
            })),
          ...g.feed_ids
            .map((id) => feeds.find((f) => f.id === id))
            .filter((f): f is Feed => !!f)
            .map((f) => ({
              isGroup: false,
              key: `f${f.id}`,
              name: f.name,
              meta: f.url,
              remove: () => void removeMember(g, "feed", f.id, f.name),
            })),
        ]
      : members.map((f) => ({
          isGroup: false,
          key: `f${f.id}`,
          name: f.name,
          meta: f.url,
          remove: null,
        }));
    return (
      <section key={key} aria-label={name} className="feed-group">
        <div
          className="feed-group-head"
          ref={menu === menuKey ? menuRef : undefined}
        >
          <button
            type="button"
            className="feed-group-toggle"
            aria-expanded={expanded}
            onClick={() => toggleCollapsed(key)}
          >
            <span className="feed-group-title">
              <svg
                aria-hidden="true"
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="var(--tx2)"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                className="feed-group-chev"
                style={{ transform: `rotate(${expanded ? 0 : -90}deg)` }}
              >
                <path d="M6 9l6 6 6-6" />
              </svg>
              <span
                className="feed-group-name"
                style={{ color: g ? "var(--tx)" : "var(--tx2)" }}
              >
                {name}
              </span>
            </span>
            <span className="feed-group-count">
              {g
                ? `${members.length}件のフィード（グループ ${g.feed_group_ids.length} · 単体 ${g.feed_ids.length}）`
                : `${members.length}件のフィード`}
            </span>
          </button>
          {g && (
            <button
              type="button"
              className="btn-outline btn-icon"
              aria-label={`${name} の操作`}
              aria-expanded={menu === menuKey}
              onClick={() => setMenu((m) => (m === menuKey ? null : menuKey))}
            >
              <MoreIcon />
            </button>
          )}
          {g && menu === menuKey && (
            <div role="menu" className="feed-menu feed-group-menu">
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenu(null);
                  setModal({ type: "name", id: g.id, name: g.name, err: "" });
                }}
              >
                グループ名を変更
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenu(null);
                  setModal({
                    type: "members",
                    group: g,
                    fg: [...g.feed_group_ids],
                    f: [...g.feed_ids],
                    conflicts: null,
                  });
                }}
              >
                フィードを登録・解除…
              </button>
              <div className="feed-menu-sep" />
              <button
                type="button"
                role="menuitem"
                className="is-danger"
                onClick={() => {
                  setMenu(null);
                  setModal({ type: "delete", group: g });
                }}
              >
                グループを削除…
              </button>
            </div>
          )}
        </div>
        {expanded && (
          <>
            {rows.length === 0 && (
              <div className="feed-group-empty sg-empty">
                <span>
                  {g
                    ? "このグループにはフィードが登録されていません"
                    : "すべてのフィードがいずれかのサマリ用グループに登録されています"}
                </span>
                {g && (
                  <button
                    type="button"
                    className="sg-link"
                    onClick={() =>
                      setModal({
                        type: "members",
                        group: g,
                        fg: [...g.feed_group_ids],
                        f: [...g.feed_ids],
                        conflicts: null,
                      })
                    }
                  >
                    フィードを登録…
                  </button>
                )}
              </div>
            )}
            {rows.map((r) => (
              <div key={r.key} className="sg-row">
                <div className="sg-row-main">
                  <div className="sg-row-line">
                    <span className="sg-badge">
                      {r.isGroup && (
                        <svg
                          aria-hidden="true"
                          width="11"
                          height="11"
                          viewBox="0 0 24 24"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2.2"
                          strokeLinejoin="round"
                        >
                          <path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" />
                        </svg>
                      )}
                      {r.isGroup ? "フィードのグループ" : "フィード"}
                    </span>
                    <span className="sg-row-name">{r.name}</span>
                  </div>
                  <div
                    className={`sg-row-meta${r.isGroup ? "" : " is-mono"}`}
                    title={r.meta}
                  >
                    {r.meta}
                  </div>
                </div>
                {r.remove && (
                  <button
                    type="button"
                    className="btn-outline sg-remove"
                    aria-label={`${r.name} を解除`}
                    onClick={r.remove}
                  >
                    解除
                  </button>
                )}
              </div>
            ))}
          </>
        )}
      </section>
    );
  };

  const membersModal = (m: Extract<Modal, { type: "members" }>) => {
    const toggle = (k: "fg" | "f", id: number) =>
      setModal({
        ...m,
        [k]: m[k].includes(id) ? m[k].filter((x) => x !== id) : [...m[k], id],
        conflicts: null,
      });
    const fgRows = [...feedGroups]
      .sort((a, b) => a.name.localeCompare(b.name, "ja"))
      .map((g) => {
        const owner = list.find(
          (x) =>
            x.id !== m.group.id &&
            (x.feed_group_ids.includes(g.id) ||
              groupFeeds(x, feeds).some((f) => f.group_id === g.id)),
        );
        const note = owner
          ? owner.feed_group_ids.includes(g.id)
            ? `「${owner.name}」に登録済み`
            : `「${owner.name}」に登録済みのフィードを含むため選べません`
          : "";
        const members = fgFeeds(g.id);
        return {
          key: g.id,
          name: g.name,
          meta: `${members.length}件: ${namesOf(members)}`,
          checked: m.fg.includes(g.id),
          disabled: !!owner || busy,
          note,
          onToggle: () => toggle("fg", g.id),
        };
      });
    const fRows = feeds.map((f) => {
      const owner = ownerOf(list, f, m.group.id, feeds);
      const via =
        owner &&
        f.group_id !== null &&
        owner.feed_group_ids.includes(f.group_id)
          ? `（グループ「${fgName(f.group_id)}」経由）`
          : "";
      const covered =
        !owner && f.group_id !== null && m.fg.includes(f.group_id);
      const note = owner
        ? `「${owner.name}」に登録済み${via}`
        : covered
          ? `グループ「${fgName(f.group_id!)}」で登録されます`
          : "";
      return {
        key: f.id,
        name: f.name,
        meta: f.url,
        checked: covered ? true : m.f.includes(f.id),
        disabled: !!owner || covered || busy,
        note,
        onToggle: () => toggle("f", f.id),
      };
    });
    const row = (r: (typeof fgRows)[number]) => (
      <label
        key={r.key}
        className="sg-pick"
        style={{ cursor: r.disabled ? "default" : "pointer" }}
      >
        <input
          type="checkbox"
          checked={r.checked}
          disabled={r.disabled}
          onChange={r.onToggle}
        />
        <span className="sg-pick-body">
          <span
            className="sg-pick-name"
            style={{ color: r.note && r.disabled ? "var(--tx3)" : "var(--tx)" }}
          >
            {r.name}
          </span>
          <span className="sg-pick-meta">{r.meta}</span>
          {r.note && <span className="sg-pick-note">{r.note}</span>}
        </span>
      </label>
    );
    return (
      <div className="modal-form">
        <p className="modal-text">
          チェックしたフィードの記事が、このグループのサマリにまとめられます。ほかのサマリ用グループに登録済みのフィードは選べません。
        </p>
        {m.conflicts && m.conflicts.length > 0 && (
          <div role="alert" className="sg-conflict">
            <div className="sg-conflict-title">
              <svg
                aria-hidden="true"
                width="15"
                height="15"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
              >
                <circle cx="12" cy="12" r="9" />
                <path d="M12 7.5v5.5M12 16.5v.01" />
              </svg>
              登録できませんでした
            </div>
            <p>
              次のフィードは、すでに別のサマリ用グループに登録されています。選択を外してから保存してください。
            </p>
            <ul>
              {m.conflicts.map((c) => (
                <li key={c.feed_id}>
                  <strong>{c.feed_name}</strong> — 「{c.summary_group_name}
                  」に登録済み
                </li>
              ))}
            </ul>
            <div className="sg-conflict-code">409 · feed_conflict</div>
          </div>
        )}
        <div className="sg-pick-list">
          <div className="sg-pick-head">購読フィードのグループ</div>
          {fgRows.length === 0 && (
            <div className="sg-pick-none">
              購読フィードのグループはありません
            </div>
          )}
          {fgRows.map(row)}
          <div className="sg-pick-head sg-pick-head-2">フィード（単体）</div>
          {fRows.map(row)}
        </div>
      </div>
    );
  };

  const title =
    modal?.type === "delete"
      ? "サマリ用グループを削除しますか？"
      : modal?.type === "members"
        ? `「${modal.group.name}」に登録するフィード`
        : modal?.type === "name"
          ? modal.id === null
            ? "サマリ用グループを作成"
            : "グループ名を変更"
          : "";
  const okLabel = busy
    ? modal?.type === "delete"
      ? "削除中…"
      : "保存中…"
    : modal?.type === "delete"
      ? "削除する"
      : modal?.type === "name" && modal.id === null
        ? "作成"
        : "保存";
  const isDanger = modal?.type === "delete";

  const onOk = () => {
    if (!modal || busy) return;
    if (modal.type === "name") void submitName(modal);
    else if (modal.type === "delete") void submitDelete(modal.group);
    else void submitMembers(modal);
  };

  return (
    <section id="dt-sg" aria-labelledby="dt-sg-h" className="sg-section">
      <div className="sg-head">
        <h2 id="dt-sg-h">サマリ用グループ</h2>
        {groups && groups.length > 0 && <span>{groups.length}件</span>}
        {groups && (
          <button
            type="button"
            className="btn-outline feed-group-create"
            onClick={() => {
              setMenu(null);
              setModal({ type: "name", id: null, name: "", err: "" });
            }}
          >
            <svg
              aria-hidden="true"
              width="13"
              height="13"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
            >
              <path d="M12 5v14M5 12h14" />
            </svg>
            グループを作成
          </button>
        )}
      </div>
      <p className="sg-lead">
        登録したフィードの記事だけで、サマリを分けて生成します。1つのフィードは1つのサマリ用グループにだけ登録できます。どこにも登録していないフィードは「その他」のサマリにまとめられます。
      </p>
      {loadError && <ApiErrorPanel onRetry={() => void load()} />}
      {groups && groups.length === 0 && (
        <div className="feed-empty">
          サマリ用グループはまだありません。
          <br />
          「グループを作成」から作ると、サマリ画面でグループごとにサマリを切り替えられます。
        </div>
      )}
      {groups && groups.length > 0 && (
        <div className="feed-groups">
          {[...sorted.map((g) => section(g)), section(null)]}
        </div>
      )}

      {modal && (
        <div
          className="modal-backdrop"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget && !busy) setModal(null);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="dt-sg-modal-t"
            className="modal"
          >
            <h2 id="dt-sg-modal-t">{title}</h2>
            {modal.type === "delete" && (
              <p className="modal-text">
                サマリ用グループ「{modal.group.name}
                」を削除します。登録されているフィード{" "}
                {groupFeeds(modal.group, feeds).length}
                件は削除されず、以降は「その他」のサマリに含まれます。
                このグループで生成済みのサマリ（履歴）は削除されず、「その他」の履歴に元のグループ名付きで残ります。
              </p>
            )}
            {modal.type === "name" && (
              <div className="modal-form">
                <div className="modal-field">
                  <label>
                    グループ名
                    <input
                      value={modal.name}
                      placeholder="例: クラウド"
                      aria-invalid={modal.err ? true : undefined}
                      style={{
                        borderColor: modal.err ? "var(--err)" : undefined,
                      }}
                      onChange={(e) =>
                        setModal({ ...modal, name: e.target.value, err: "" })
                      }
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.nativeEvent.isComposing)
                          onOk();
                      }}
                    />
                  </label>
                  {modal.err && (
                    <div role="alert" className="modal-field-err">
                      <span>{modal.err}</span>
                    </div>
                  )}
                </div>
              </div>
            )}
            {modal.type === "members" && membersModal(modal)}
            <div className="modal-actions">
              <button
                type="button"
                className="btn-cancel"
                disabled={busy}
                onClick={() => setModal(null)}
              >
                キャンセル
              </button>
              <button
                type="button"
                className="btn-ok"
                style={{
                  background: isDanger ? "var(--err)" : "var(--ac)",
                  color: isDanger ? "#fff" : "var(--onAc)",
                }}
                disabled={busy}
                onClick={onOk}
              >
                {okLabel}
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
