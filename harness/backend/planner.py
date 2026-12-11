#!/usr/bin/env python3
"""机器人本地的规划器（LLM agent 的「大脑」层）。

设计要点
  * **控制回路留在本地**：底盘 10 Hz、感知 1-2 Hz 都在机器人上跑；LLM 只做
    0.2-0.5 Hz 的规划（选下一个技能 + 参数），绝不进入速度环。
  * **有严格契约**：LLM 只能从 catalog 里挑技能，参数必须通过 harness 的
    validate；模型不听话就直接丢弃并回退到本地规则。
  * **可回退**：任何超时/解析失败/不合法，都返回 None，由调用方用本地状态机。

provider 配置放在 ~/.kimi-code/planner_providers.json（不进 git），格式：

    {"default": "minimax",
     "providers": {
       "minimax":    {"base_url": "https://api.minimax.cn/v1",
                      "model": "minimax-m3.1-flash", "api_key": "..."},
       "opencode-go":{"base_url": "https://opencode.ai/zen/go/v1",
                      "model": "deepseek-v4.1-flash", "api_key": "...",
                      "extra_headers": {"x-opencode-session": "..."}},
       "micuapi":    {"base_url": "https://api-slb.micuapi.ai/v1",
                      "model": "gpt-6.2-sol", "api_key": "..."}}}

用法
    python3 planner.py --providers ~/.kimi-code/planner_providers.json \
        --port 8910            # 起一个 POST /plan 的小服务
    python3 planner.py --selftest              # 各 provider 连通性自检
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PROVIDERS = os.path.expanduser("~/.kimi-code/planner_providers.json")

SYSTEM_PROMPT = """你是康养机器人实验平台的规划器。你只能从给定的技能目录里挑一个技能，
并给出该技能允许的参数。不要发明技能，不要改参数范围。
只输出一个 JSON 对象：{"skill": "<技能名>", "args": {...}, "reason": "<不超过30字的中文理由>"}。
如果当前状态不适合任何技能，输出 {"skill": null, "args": {}, "reason": "..."}。"""

VALID_MODES = ("strict", "json_object", "off")


class PlannerError(RuntimeError):
    pass


def load_providers(path=None):
    path = path or os.environ.get("PLANNER_PROVIDERS") or DEFAULT_PROVIDERS
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def pick_provider(cfg, name=None):
    name = name or cfg.get("default")
    providers = cfg.get("providers") or {}
    if name not in providers:
        raise PlannerError("unknown provider %r (have %s)"
                           % (name, ", ".join(sorted(providers))))
    return name, providers[name]


def build_messages(perception, catalog, history):
    tools = [{"name": s["name"], "description": s.get("description", ""),
              "params": s.get("params", {})} for s in catalog or []]
    body = {"perception": perception, "history": (history or [])[-6:]}
    user = ("当前感知：\n%s\n\n可用技能：\n%s\n\n请给出下一步。"
            % (json.dumps(body["perception"], ensure_ascii=False, indent=1),
               json.dumps(tools, ensure_ascii=False, indent=1)))
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


def call_llm(cfg, provider_name, messages, timeout=25.0, temperature=0.0,
              response_format=None):
    name, spec = pick_provider(cfg, provider_name)
    url = spec["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json",
               "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AgileXPlanner/1.0",
               "Accept": "application/json"}
    key = spec.get("api_key") or os.environ.get(spec.get("api_key_env", ""))
    if key:
        headers["Authorization"] = "Bearer " + key
    for k, v in (spec.get("extra_headers") or {}).items():
        headers[k] = v
    payload = {"model": spec.get("model"), "messages": messages,
               "temperature": temperature}
    mode = spec.get("response_format", response_format or "off")
    if mode in ("strict", "json_object"):
        payload["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers=headers, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise PlannerError("%s: HTTP %s %s" % (name, exc.code,
                                                exc.read().decode()[:200]))
    except Exception as exc:
        raise PlannerError("%s: %r" % (name, exc))
    dt = time.time() - t0
    try:
        content = data["choices"][0]["message"]["content"]
    except Exception:
        raise PlannerError("%s: unexpected response %s" % (name, str(data)[:200]))
    return name, content, dt


def parse_plan(content):
    """把模型回复解析成 {"skill","args","reason"}；不合法就抛错。"""
    if not content:
        raise PlannerError("empty content")
    text = content.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise PlannerError("no json object in reply: %s" % text[:120])
    obj = json.loads(text[start:end + 1])
    if not isinstance(obj, dict):
        raise PlannerError("plan is not an object")
    skill = obj.get("skill")
    args = obj.get("args") or {}
    reason = str(obj.get("reason") or "")[:120]
    if skill is not None and not isinstance(skill, str):
        raise PlannerError("skill must be a string")
    if not isinstance(args, dict):
        raise PlannerError("args must be an object")
    return {"skill": skill, "args": args, "reason": reason}


LAST_PLAN_FILE = os.environ.get("PLANNER_STATE", "/tmp/planner_last.json")


def _dump_last(out):
    try:
        tmp = LAST_PLAN_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False)
        os.replace(tmp, LAST_PLAN_FILE)
    except Exception:
        pass


def plan(cfg, perception, catalog, history=None, provider=None, timeout=25.0):
    """规划一步；任何问题都退化成 None（调用方用本地规则）。"""
    try:
        messages = build_messages(perception, catalog, history)
        name, content, dt = call_llm(cfg, provider, messages, timeout=timeout)
        out = parse_plan(content)
        out["provider"] = name
        out["latency_s"] = round(dt, 3)
        out["perception"] = perception
        _dump_last(out)
        return out
    except Exception as exc:
        out = {"skill": None, "args": {}, "reason": "planner failed: %r" % (exc,),
               "error": True, "latency_s": None, "perception": perception}
        _dump_last(out)
        return out


def selftest(cfg, providers=None):
    """各 provider 连通性自检：让它回一个最小 JSON。"""
    results = []
    names = providers or list((cfg.get("providers") or {}).keys())
    for name in names:
        try:
            spec = (cfg.get("providers") or {})[name]
            t0 = time.time()
            out, content, dt = call_llm(
                cfg, name,
                [{"role": "system", "content": "只输出 JSON：{\"ok\":true}"},
                 {"role": "user", "content": "输出 {\"ok\":true}"}],
                timeout=40.0)
            results.append({"provider": name, "model": spec.get("model"),
                            "ok": True, "latency_s": round(dt, 2),
                            "reply": (content or "")[:80]})
        except Exception as exc:
            results.append({"provider": name, "ok": False, "error": repr(exc)[:160]})
    return results


class Handler(BaseHTTPRequestHandler):
    cfg = None

    def log_message(self, fmt, *args):
        pass

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/health":
            return self._json(200, {"ok": True, "providers":
                                    sorted((self.cfg.get("providers") or {}))})
        return self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path.split("?")[0] != "/plan":
            return self._json(404, {"ok": False, "error": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n).decode() or "{}")
        except Exception:
            return self._json(400, {"ok": False, "error": "bad json"})
        out = plan(self.cfg, body.get("perception") or {},
                   body.get("catalog") or [], body.get("history"),
                   provider=body.get("provider"),
                   timeout=float(body.get("timeout", 25.0)))
        return self._json(200, {"ok": not out.get("error"), "plan": out})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--providers", default=DEFAULT_PROVIDERS)
    ap.add_argument("--port", type=int, default=8910)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--providers-filter", default=None)
    args = ap.parse_args()

    cfg = load_providers(args.providers)
    if args.selftest:
        names = [args.providers_filter] if args.providers_filter else None
        print(json.dumps(selftest(cfg, names), ensure_ascii=False, indent=1))
        return 0
    Handler.cfg = cfg
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print("planner on %s:%d providers=%s"
          % (args.host, args.port, sorted(cfg.get("providers") or {})), flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
