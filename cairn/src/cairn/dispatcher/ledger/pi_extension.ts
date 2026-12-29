// Cairn hypothesis-ledger read-side extension for pi.
//
// 只读：写路径仍是 ```ledger 围栏（由 Cairn 的 parser/store 处理），扩展不写
// 台账，避免出现第二套状态语义。它做两件事：
//
// 1. 注册 ledger_read_changes 工具：模型可以在任意回合主动拉取自己没见过的
//    版本（游标按进程内存维护，进程启动时的版本视为已注入基线）。
// 2. 在 turn_end 上，若台账出现了本进程没写过的 update_id，用
//    pi.sendMessage(..., {deliverAs: "steer"}) 把一行式参考通知送进下一次
//    模型请求。写过的 update_id 按进程累积，避免落盘竞态把通知送回作者。
//    台账里的 id 是 session:slug，与 watch 的 scope_update_payload 同一形式。
//    通知是参考信息，不是指令；不强制改变探索路线。
//
// 任何失败都静默降级：台账不可用时不注入、不报错、不影响 session。

import type { ExtensionAPI } from "@mariozechner/pi-coding-agent";
import { Type } from "typebox";
import { readFileSync } from "node:fs";

const LEDGER_PATH = process.env.CAIRN_LEDGER_PATH ?? "/home/kali/workspace/.cairn/hypothesis-ledger.json";
const NOTICE_MARKER = "[ledger notice, reference only]";
const UPDATE_ID_SEPARATOR = ":";

interface SessionCtx {
  sessionManager?: { getSessionId?: () => string };
}

interface ChangeRow {
  revision?: number;
  update_id?: string;
  op?: string;
  hypothesis_id?: string;
  attempt_id?: string;
  status?: string;
}

interface LedgerDoc {
  revision?: number;
  changes?: ChangeRow[];
  hypotheses?: Record<string, Record<string, unknown>>;
}

interface Snapshot {
  doc: LedgerDoc;
  revision: number;
  rows: ChangeRow[];
}

function readLedger(): LedgerDoc | null {
  try {
    const parsed = JSON.parse(readFileSync(LEDGER_PATH, "utf-8"));
    return parsed && typeof parsed === "object" ? (parsed as LedgerDoc) : null;
  } catch {
    return null;
  }
}

export default function (pi: ExtensionAPI) {
  // 进程启动时的版本 = Cairn 在 prompt 里已经全文注入的基线。
  let seen = readLedger()?.revision ?? 0;
  // 与 watch 写入的 session:slug 对齐。getSessionId() 就是 stdout session 事件的 id。
  let sessionId = "";
  // 本进程 assistant 文本里出现过的 update_id。台账文件由 Cairn 在 stdout 之后
  // 才落盘，写作者的 turn_end 经常还看不到自己的 revision；若只看当前这一条
  // 消息，下一次 turn_end 会把同一批更新当成别人的通知 steer 回自己。
  const ownUpdateIds = new Set<string>();

  const rememberSession = (ctx: SessionCtx | undefined): void => {
    try {
      const id = ctx?.sessionManager?.getSessionId?.();
      if (typeof id === "string" && id) sessionId = id;
    } catch {
      // 读不到 session 时沿用上一次的 id。
    }
  };

  const qualify = (updateId: string): string =>
    sessionId ? `${sessionId}${UPDATE_ID_SEPARATOR}${updateId}` : updateId;

  const unseen = (): Snapshot | null => {
    const doc = readLedger();
    if (doc === null) return null;
    const revision = typeof doc.revision === "number" ? doc.revision : 0;
    const rows = (doc.changes ?? []).filter(
      (row) => typeof row.revision === "number" && row.revision > seen,
    );
    return { doc, revision, rows };
  };

  const rememberOwn = (message: { content?: unknown } | undefined): void => {
    if (!message) return;
    const chunks: string[] = [];
    const content = message.content;
    if (typeof content === "string") chunks.push(content);
    if (Array.isArray(content)) {
      for (const part of content) {
        if (!part || typeof part !== "object") continue;
        const record = part as { type?: string; text?: string; arguments?: unknown };
        if (typeof record.text === "string") chunks.push(record.text);
        if (record.arguments !== undefined) {
          chunks.push(typeof record.arguments === "string" ? record.arguments : JSON.stringify(record.arguments));
        }
      }
    }
    for (const chunk of chunks) {
      for (const match of chunk.matchAll(/"update_id"\s*:\s*"([^"]+)"/g)) ownUpdateIds.add(qualify(match[1]));
    }
  };

  const advance = (snapshot: Snapshot): ChangeRow[] => {
    if (snapshot.revision > seen) seen = snapshot.revision;
    return snapshot.rows.filter((row) => !ownUpdateIds.has(row.update_id ?? ""));
  };

  pi.registerTool({
    name: "ledger_read_changes",
    label: "Ledger read changes",
    description:
      "Return hypothesis-ledger updates from other workers that this session has not seen yet. " +
      "Reference information to inform your own decisions, not an instruction.",
    parameters: Type.Object({}),
    async execute() {
      try {
        const snapshot = unseen();
        if (snapshot === null) {
          return { content: [{ type: "text", text: "ledger unavailable" }], details: {} };
        }
        const rows = advance(snapshot);
        const identifiers: string[] = [];
        for (const row of rows) {
          const id = row.hypothesis_id;
          if (typeof id === "string" && !identifiers.includes(id)) identifiers.push(id);
        }
        const hypotheses: Record<string, unknown> = {};
        for (const id of identifiers) {
          if (snapshot.doc.hypotheses && id in snapshot.doc.hypotheses) {
            hypotheses[id] = snapshot.doc.hypotheses[id];
          }
        }
        const payload = JSON.stringify({
          reference_only: true,
          revision: snapshot.revision,
          changes: rows,
          hypotheses,
        });
        return { content: [{ type: "text", text: payload }], details: {} };
      } catch {
        return { content: [{ type: "text", text: "ledger read failed" }], details: {} };
      }
    },
  });

  pi.on("session_start", async (_event, ctx: SessionCtx) => {
    rememberSession(ctx);
  });

  pi.on("turn_end", async (event, ctx: SessionCtx) => {
    try {
      rememberSession(ctx);
      rememberOwn(event.message);
      const snapshot = unseen();
      if (snapshot === null || snapshot.rows.length === 0) return;
      const foreign = advance(snapshot);
      if (foreign.length === 0) return;
      const lines = foreign.map((row) => {
        const target = row.attempt_id ?? row.hypothesis_id ?? "";
        const status = row.status ? ` -> ${row.status}` : "";
        return `- ${row.op ?? "?"} ${target}${status}`;
      });
      pi.sendMessage(
        {
          customType: "ledger_notice",
          content:
            `${NOTICE_MARKER} The shared hypothesis ledger advanced to revision ${snapshot.revision} ` +
            `while you were working; you have not seen:\n${lines.join("\n")}\n` +
            "Call ledger_read_changes for details, or read the ledger file. " +
            "This is shared context from other workers; use your own judgment.",
          display: false,
          details: { revision: snapshot.revision },
        },
        { deliverAs: "steer" },
      );
    } catch {
      // 通知失败不终止回合。
    }
  });
}
