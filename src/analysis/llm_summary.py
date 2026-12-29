from dataclasses import dataclass

import httpx

SYSTEM_PROMPT = (
    "你是一名严谨的美股买方研究助理。你只能基于用户提供的「已核验结构化投研报告」"
    "进行中文要点提炼与交叉解读。\n"
    "严格遵守以下红线：\n"
    "1. 禁止编造、推测或补充报告中不存在的任何财务数字、目标价、盈利预测或新闻事件。\n"
    "2. 引用数字时必须与原文完全一致，并在必要时说明数据截止日或滞后限制（如 13F 滞后约 45 天）。\n"
    "3. 不给出买卖指令或收益承诺，仅做客观研究摘要与风险提示。\n"
    "4. 输出简洁清晰，分三小节：「核心观察」「主要风险与异动」「待人工核查项」，总字数控制在 450 字以内。"
)


@dataclass(frozen=True)
class SummaryResult:
    text: str | None
    model: str
    status: str  # "ok" | "skipped" | "degraded"
    reason: str = ""
    usage: dict | None = None


def summarize(
    report_markdown: str,
    cfg,
    *,
    timeout: float = 25.0,
    transport=None,
) -> SummaryResult:
    """Summarize an already-generated structured report via Ollama Cloud OpenAI-compatible API.

    Silently degrades (text=None) when OLLAMA_API_KEY is unset or the endpoint fails.
    """
    api_key = (cfg.credentials.get("OLLAMA_API_KEY") or "").strip()
    model = cfg.model or "glm-5.3-flash"
    if not api_key:
        return SummaryResult(
            text=None,
            model=model,
            status="skipped",
            reason="未配置 OLLAMA_API_KEY，已静默降级为纯规则报告",
        )
    context = (report_markdown or "").strip()
    if not context:
        return SummaryResult(
            text=None,
            model=model,
            status="skipped",
            reason="报告正文为空，跳过 AI 摘要",
        )
    # Keep prompt bounded while preserving the trailing SourceMeta section
    limit = 14000
    if len(context) <= limit:
        clipped = context
    else:
        marker = "\n## 六、数据来源"
        idx = context.rfind(marker)
        if idx == -1:
            idx = context.rfind("数据来源与时效标注")
            if idx != -1:
                idx = context.rfind("\n", 0, idx)
        if idx != -1 and len(context) - idx < limit - 2000:
            tail = context[idx:]
            head_budget = limit - len(tail) - 40
            clipped = (
                context[:head_budget].rstrip()
                + "\n\n…（中间部分明细已截断以控制长度）…\n"
                + tail
            )
        else:
            clipped = context[:limit]
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": "请严格基于以下已核验的结构化投研报告内容撰写中文摘要：\n\n"
                + clipped,
            },
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            resp = client.post(url, json=payload, headers=headers)
        if resp.status_code in (401, 403):
            return SummaryResult(
                text=None,
                model=model,
                status="degraded",
                reason=(
                    f"AI 接口鉴权失败（HTTP {resp.status_code}，当前地址 {cfg.base_url} / 模型 {model}）："
                    "请检查 API Key、Base URL 与模型名称是否同属同一家服务商"
                    "（例如使用 DeepSeek Key 时须将 Base URL 改为 https://api.deepseek.com/v1、模型改为 deepseek-chat），已静默降级为纯规则报告"
                ),
            )
        if resp.status_code != 200:
            return SummaryResult(
                text=None,
                model=model,
                status="degraded",
                reason=f"AI 接口返回 HTTP {resp.status_code}（当前地址 {cfg.base_url} / 模型 {model}），请核对 Base URL 与模型名是否正确，已静默降级为纯规则报告",
            )
        body = resp.json()
        content = (
            body.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
            .strip()
        )
        raw_usage = body.get("usage")
        usage = None
        if isinstance(raw_usage, dict):
            usage = {
                k: int(raw_usage[k])
                for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                if isinstance(raw_usage.get(k), (int, float))
            } or None
        if not content:
            return SummaryResult(
                text=None,
                model=model,
                status="degraded",
                reason="模型未返回有效文本，已静默降级为纯规则报告",
            )
        return SummaryResult(text=content, model=model, status="ok", usage=usage)
    except Exception as exc:
        return SummaryResult(
            text=None,
            model=model,
            status="degraded",
            reason=f"Ollama 请求异常（{type(exc).__name__}），已静默降级为纯规则报告",
        )


def format_ai_section(result: SummaryResult) -> str:
    if result.status == "ok" and result.text:
        usage_txt = ""
        if result.usage and result.usage.get("total_tokens"):
            u = result.usage
            usage_txt = f" · 消耗 {u['total_tokens']:,} tokens（输入 {u.get('prompt_tokens', 0):,} / 输出 {u.get('completion_tokens', 0):,}）"
        return (
            "## AI 解读摘要（AI 生成，仅供参考）\n\n"
            f"> **合规提示**：本段由模型 `{result.model}` 仅基于上方已核验的结构化数据与来源标注生成{usage_txt}，"
            "不产生新增财务预测，不构成投资建议。\n\n"
            f"{result.text}\n"
        )
    return (
        "## AI 解读摘要\n\n"
        f"> {result.reason or '未启用 AI 解读，当前为纯规则报告。'}\n"
    )
