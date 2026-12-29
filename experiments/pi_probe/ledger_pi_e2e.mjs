// Hypothesis Ledger v3 的 mock-Pi 端到端验证（零模型 API）。
//
// 目的：证明"另一名 Worker 写入台账后，正在运行的 Worker 在下一次模型请求里
// 真的能看到增量"——而不只是 Cairn 进程内部的 watch.notices。
//
// 用真实的 pi（@mariozechner/pi-coding-agent）+ 只读台账扩展，provider 指向
// 本脚本内启动的 stub /chat/completions（SSE）。stub 在第 1 次请求时把一条
// 假设写进共享台账文件（模拟 Worker A 的写入）。
//
// 两个场景：
//   steer —— 第 1 回合用内置 read 工具，模型没有拉取；扩展在 turn_end 把
//           "[ledger notice, reference only]" 以 steer 送进第 2 次请求。
//   pull  —— 第 1 回合直接调用 ledger_read_changes；工具结果带着 Worker A 的
//           假设进入第 2 次请求；因为拉取推进了游标，不再重复 steer。
//
// 运行（需要 Node >= 20.6 与已安装依赖的 pi 包目录）：
//   node ledger_pi_e2e.mjs <pi包目录> <工作目录> <pi_extension.ts> <steer|pull>

import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { mkdirSync, readFileSync, writeFileSync, rmSync, copyFileSync } from "node:fs";
import { join, resolve } from "node:path";

const [, , piPackageDir, workDirRaw, extensionSourceRaw, scenarioRaw] = process.argv;
const scenario = scenarioRaw ?? "steer";
if (!piPackageDir || !workDirRaw || !extensionSourceRaw || !["steer", "pull", "self"].includes(scenario)) {
  console.error("usage: node ledger_pi_e2e.mjs <pi-package-dir> <work-dir> <pi_extension.ts> <steer|pull|self>");
  process.exit(2);
}
const PI_CLI = join(resolve(piPackageDir), "dist", "cli.js");
const WORK = resolve(workDirRaw);
const EXT_SOURCE = resolve(extensionSourceRaw);
const NOTICE_MARKER = "[ledger notice, reference only]";
const STATEMENT = "flag is hidden in the ECS simulation config";

function fail(message) {
  console.error(`FAIL ${message}`);
  process.exit(1);
}

rmSync(WORK, { recursive: true, force: true });
mkdirSync(join(WORK, "agent", "sessions"), { recursive: true });

const ledgerPath = join(WORK, "ledger.json");
writeFileSync(ledgerPath, JSON.stringify({
  schema: "hypothesis-ledger-v3",
  task_id: "probe",
  created_ns: null,
  updated_ns: null,
  revision: 0,
  hypotheses: {},
  sessions: [],
  parser_receipts: [],
  processed_update_ids: [],
  changes: [],
}));
const extensionPath = join(WORK, "ledger-extension.ts");
copyFileSync(EXT_SOURCE, extensionPath);

// models.json 与 Cairn 的 PiDriver._wrap_with_models 同构。
const port = 18000 + (process.pid % 20000);
const models = {
  providers: {
    cairn: {
      baseUrl: `http://127.0.0.1:${port}`,
      api: "openai-completions",
      apiKey: "probe-key",
      models: [{ id: "mock-model", name: "mock-model", contextWindow: 128000 }],
    },
  },
};
writeFileSync(join(WORK, "agent", "models.json"), JSON.stringify(models));

const requests = [];
let wroteLedger = false;
const sse = (response, chunks) => {
  response.writeHead(200, { "content-type": "text/event-stream" });
  for (const chunk of chunks) {
    response.write(`data: ${JSON.stringify(chunk)}\n\n`);
  }
  response.write("data: [DONE]\n\n");
  response.end();
};
const chunk = (id, delta, finish) => ({
  id, object: "chat.completion.chunk", created: 1, model: "mock-model",
  choices: [{ index: 0, delta, finish_reason: finish ?? null }],
});
const readCallChunks = (id) => [
  chunk(id, { role: "assistant", content: "" }),
  chunk(id, { content: "reading a session file first" }),
  chunk(id, { tool_calls: [{ index: 0, id: "call-1", type: "function", function: { name: "read", arguments: "" } }] }),
  chunk(id, { tool_calls: [{ index: 0, function: { arguments: JSON.stringify({ path: extensionPath }) } }] }),
  chunk(id, {}, "tool_calls"),
];
const selfWriteChunks = (id) => [
  chunk(id, { role: "assistant", content: "" }),
  chunk(id, { content: "```ledger\n" + JSON.stringify({ update_id: "u-self", ops: [{ op: "add_hypothesis", hypothesis_id: "h1", statement: STATEMENT }] }) + "\n```" }),
  chunk(id, { tool_calls: [{ index: 0, id: "call-1", type: "function", function: { name: "read", arguments: "" } }] }),
  chunk(id, { tool_calls: [{ index: 0, function: { arguments: JSON.stringify({ path: extensionPath }) } }] }),
  chunk(id, {}, "tool_calls"),
];
const pullCallChunks = (id) => [
  chunk(id, { role: "assistant", content: "" }),
  chunk(id, { content: "checking the shared ledger" }),
  chunk(id, { tool_calls: [{ index: 0, id: "call-1", type: "function", function: { name: "ledger_read_changes", arguments: "" } }] }),
  chunk(id, { tool_calls: [{ index: 0, function: { arguments: "{}" } }] }),
  chunk(id, {}, "tool_calls"),
];

const server = createServer((request, response) => {
  if (!request.url || !request.url.startsWith("/chat/completions")) {
    response.writeHead(404).end();
    return;
  }
  let body = "";
  request.on("data", (part) => { body += part; });
  request.on("end", () => {
    const parsed = JSON.parse(body);
    requests.push(parsed);
    const id = `chatcmpl-${requests.length}`;
    if (requests.length === 1) {
      // 模拟一名 Worker 的写入：steer/pull 场景模拟"别的 Worker"（u-a1）；
      // self 场景模拟本 Worker 自己的围栏写入（u-self），扩展不应通知自己。
      const own = scenario === "self";
      const ledger = JSON.parse(readFileSync(ledgerPath, "utf-8"));
      ledger.revision = 1;
      ledger.hypotheses.h1 = {
        hypothesis_id: "h1", statement: STATEMENT, status: "OPEN",
        supporting_evidence: [], contradicting_evidence: [], attempts: {},
        created_ns: 1, updated_ns: 1,
      };
      ledger.changes = [{
        revision: 1, update_id: own ? "u-self" : "u-a1",
        op: "add_hypothesis", hypothesis_id: "h1",
      }];
      writeFileSync(ledgerPath, JSON.stringify(ledger));
      wroteLedger = true;
      if (scenario === "self") {
        // 围栏出现在自己的 assistant 文本里（update_id=u-self），且台账已被
        // （模拟 Cairn watch 的）stub 写入；扩展必须抑制对自己的通知。
        sse(response, selfWriteChunks(id));
      } else {
        sse(response, scenario === "steer" ? readCallChunks(id) : pullCallChunks(id));
      }
      return;
    }
    sse(response, [
      chunk(id, { role: "assistant", content: "" }),
      chunk(id, { content: "ledger changes observed; continuing" }),
      chunk(id, {}, "stop"),
    ]);
  });
});

server.listen(port, "127.0.0.1", () => {
  const child = spawn(process.execPath, [
    PI_CLI,
    "--provider", "cairn",
    "--model", "mock-model",
    "--mode", "json",
    "--no-extensions",
    "--no-skills",
    "--no-prompt-templates",
    "--no-themes",
    "--no-context-files",
    "--tools", "read,write,edit,bash,grep,find,ls,ledger_read_changes",
    "-e", extensionPath,
    "--session-dir", join(WORK, "agent", "sessions"),
    "-p", "probe: check the shared ledger for other workers' updates",
  ], {
    env: { ...process.env, PI_CODING_AGENT_DIR: join(WORK, "agent"), CAIRN_LEDGER_PATH: ledgerPath },
    stdio: ["ignore", "pipe", "pipe"],
  });
  const stdoutLines = [];
  let stderrTail = "";
  child.stdout.on("data", (part) => {
    for (const line of part.toString().split("\n")) {
      const trimmed = line.trim();
      if (trimmed) stdoutLines.push(trimmed);
    }
  });
  child.stderr.on("data", (part) => { stderrTail = (stderrTail + part.toString()).slice(-4000); });
  const deadline = setTimeout(() => { child.kill("SIGKILL"); }, 120000);
  child.on("exit", () => {
    clearTimeout(deadline);
    server.close();
    try {
      writeFileSync(join(WORK, "stdout.jsonl"), stdoutLines.join("\n") + "\n");
      verify(stdoutLines, stderrTail);
    } catch (error) {
      fail(`verification error: ${error}`);
    }
  });
});

function verify(stdoutLines, stderrTail) {
  if (!wroteLedger) fail("stub never wrote the simulated foreign update");
  if (requests.length !== 2) fail(`expected exactly 2 model requests, got ${requests.length}`);
  const extensionErrors = stdoutLines.filter((line) => line.toLowerCase().includes("extension error"));
  if (extensionErrors.length > 0) fail(`extension failed to load: ${extensionErrors[0].slice(0, 200)}`);

  const events = stdoutLines.map((line) => { try { return JSON.parse(line); } catch { return null; } })
    .filter((event) => event !== null);
  const noticeEvents = events.filter(
    (event) => event.type === "message_end" && event.message?.role === "custom"
      && event.message?.customType === "ledger_notice",
  );

  const second = requests[1];
  const text = (message) => typeof message.content === "string"
    ? message.content
    : (message.content ?? []).filter((part) => part.type === "text").map((part) => part.text).join("\n");

  const steered = second.messages.filter((message) => message.role === "user" && text(message).startsWith(NOTICE_MARKER));
  const firstNoticed = requests[0].messages.some((message) => message.role === "user" && text(message).startsWith(NOTICE_MARKER));
  if (scenario === "self") {
    if (steered.length !== 0 || noticeEvents.length !== 0) {
      fail(`own write must not notify itself, got notice=${steered.length} event=${noticeEvents.length}`);
    }
  } else if (scenario === "steer") {
    if (noticeEvents.length !== 1) {
      fail(`expected the steered ledger notice on the pi event stream, got ${noticeEvents.length}; stderr tail: ${stderrTail.slice(-600)}`);
    }
    if (steered.length !== 1) {
      fail(`expected exactly 1 steered ledger notice in request 2, got ${steered.length}`);
    }
    if (firstNoticed) fail("notice leaked into the first request before the foreign write");
    const steerText = text(steered[0]);
    if (!steerText.includes("revision 1") || !steerText.includes("add_hypothesis h1")) {
      fail(`steer notice missing delta details: ${steerText.slice(0, 200)}`);
    }
  } else {
    const toolResults = second.messages.filter((message) => message.role === "tool");
    if (!toolResults.some((message) => text(message).includes(STATEMENT))) {
      fail("tool result for ledger_read_changes did not reach the second model request");
    }
    if (steered.length !== 0 || noticeEvents.length !== 0) {
      fail(`pull consumed the delta; expected no duplicate steer, got notice=${steered.length} event=${noticeEvents.length}`);
    }
  }

  if (scenario === "self") {
    console.log(`PASS scenario=self own write did not notify itself; requests=${requests.length}`);
  } else if (scenario === "pull") {
    console.log(`PASS scenario=pull ledger_read_changes result reached request 2; no duplicate steer; requests=${requests.length}`);
  } else {
    console.log(`PASS scenario=steer steered notice reached request 2 (${noticeEvents.length} event on stream); requests=${requests.length}`);
  }
}
