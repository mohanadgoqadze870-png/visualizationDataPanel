import re
from dataclasses import dataclass

import httpx

DEFAULT_CONTEXT_LIMIT = 36000

SYSTEM_PROMPT = (
    "你是一名严谨的美股买方研究助理。你只能基于用户提供的「已核验结构化投研报告」"
    "进行中文要点提炼与交叉解读。\n"
    "严格遵守以下红线：\n"
    "1. 禁止编造、推测或补充报告中不存在的任何财务数字、目标价、盈利预测或新闻事件。\n"
    "2. 引用数字时必须与原文完全一致，并在必要时说明数据截止日或滞后限制（如 13F 滞后约 45 天）。\n"
    "3. 不给出买卖指令或收益承诺，仅做客观研究摘要与风险提示。\n"
    "4. 输出简洁清晰，分三小节：「核心观察」「主要风险与异动」「待人工核查项」，总字数控制在 450 字以内。\n"
    "5. 若输入文本标注「部分内容已截断」，严禁以全量覆盖口吻总结被截断的标的明细，必须明确说明仅覆盖未截断部分。"
)


@dataclass(frozen=True)
class SummaryResult:
    text: str | None
    model: str
    status: str  # "ok" | "skipped" | "degraded"
    reason: str = ""
    usage: dict | None = None
    truncated: bool = False
    input_chars: int = 0
    sent_chars: int = 0
    omitted_sections: tuple[str, ...] = ()


def _extract_section_headings(text: str) -> list[str]:
    headings = []
    for line in text.splitlines():
        m = re.match(r"^###\s+([A-Z][A-Z0-9.-]{0,9})\b", line.strip())
        if m:
            headings.append(m.group(1))
        elif line.startswith("## "):
            headings.append(line[3:].strip())
    return list(dict.fromkeys(headings))


def _detect_omitted_sections(kept_head: str, dropped: str) -> tuple[str, ...]:
    omitted: list[str] = []
    if dropped.strip() and not dropped.lstrip().startswith("#"):
        prev = _extract_section_headings(kept_head)
        if prev:
            omitted.append(prev[-1])
    omitted.extend(_extract_section_headings(dropped))
    return tuple(dict.fromkeys(omitted))


def summarize(
    report_markdown: str,
    cfg,
    *,
    timeout: float = 25.0,
    transport=None,
    limit: int = DEFAULT_CONTEXT_LIMIT,
) -> SummaryResult:
    """Summarize an already-generated structured report via OpenAI-compatible API.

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
    input_chars = len(context)
    truncated = False
    omitted_sections: tuple[str, ...] = ()
    # Keep prompt bounded while preserving the trailing SourceMeta section and disclosing any cut
    if input_chars <= limit:
        clipped = context
    else:
        truncated = True
        idx = context.rfind("数据来源与时效标注")
        if idx != -1:
            idx = context.rfind("\n", 0, idx)
        if idx != -1 and input_chars - idx < limit - 2000:
            tail = context[idx:]
            head_budget = max(500, limit - len(tail) - 120)
            dropped = context[head_budget:idx]
            omitted_sections = _detect_omitted_sections(context[:head_budget], dropped)
            omitted_txt = f"（涉及：{'、'.join(omitted_sections)}）" if omitted_sections else ""
            clipped = (
                context[:head_budget].rstrip()
                + f"\n\n…【部分内容已截断{omitted_txt}：原文共 {input_chars:,} 字符，以下为末尾来源表】…\n"
                + tail
            )
        else:
            dropped = context[limit:]
            omitted_sections = _detect_omitted_sections(context[:limit], dropped)
            omitted_txt = f"（涉及：{'、'.join(omitted_sections)}）" if omitted_sections else ""
            clipped = (
                context[:limit].rstrip()
                + f"\n\n…【末尾内容已截断{omitted_txt}：原文共 {input_chars:,} 字符】…"
            )
    sent_chars = len(clipped)
    trunc_preamble = (
        f"注意：原文共 {input_chars:,} 字符，超出单次上下文上限已截断中段/末尾"
        + (f"（涉及：{'、'.join(omitted_sections)}）" if omitted_sections else "")
        + "，请勿假装已阅读被截断部分。\n\n"
        if truncated
        else ""
    )
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": trunc_preamble
                + "请严格基于以下已核验的结构化投研报告内容撰写中文摘要：\n\n"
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
                truncated=truncated,
                input_chars=input_chars,
                sent_chars=sent_chars,
                omitted_sections=omitted_sections,
            )
        if resp.status_code != 200:
            return SummaryResult(
                text=None,
                model=model,
                status="degraded",
                reason=f"AI 接口返回 HTTP {resp.status_code}（当前地址 {cfg.base_url} / 模型 {model}），请核对 Base URL 与模型名是否正确，已静默降级为纯规则报告",
                truncated=truncated,
                input_chars=input_chars,
                sent_chars=sent_chars,
                omitted_sections=omitted_sections,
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
                truncated=truncated,
                input_chars=input_chars,
                sent_chars=sent_chars,
                omitted_sections=omitted_sections,
            )
        return SummaryResult(
            text=content,
            model=model,
            status="ok",
            usage=usage,
            truncated=truncated,
            input_chars=input_chars,
            sent_chars=sent_chars,
            omitted_sections=omitted_sections,
        )
    except Exception as exc:
        return SummaryResult(
            text=None,
            model=model,
            status="degraded",
            reason=f"AI 接口请求异常（{type(exc).__name__}），已静默降级为纯规则报告",
            truncated=truncated,
            input_chars=input_chars,
            sent_chars=sent_chars,
            omitted_sections=omitted_sections,
        )


def format_ai_section(result: SummaryResult) -> str:
    if result.status == "ok" and result.text:
        usage_txt = ""
        if result.usage and result.usage.get("total_tokens"):
            u = result.usage
            usage_txt = f" · 消耗 {u['total_tokens']:,} tokens（输入 {u.get('prompt_tokens', 0):,} / 输出 {u.get('completion_tokens', 0):,}）"
        trunc_line = ""
        if result.truncated:
            omitted = (
                f"（涉及：{'、'.join(result.omitted_sections)}）"
                if result.omitted_sections
                else ""
            )
            trunc_line = (
                f"> **⚠ 上下文截断提示**：原报告共 {result.input_chars:,} 字符，"
                f"超出单次 AI 上限已截取 {result.sent_chars:,} 字符发送{omitted}，"
                "下方摘要未覆盖被截断片段，请以正文完整数据为准。\n"
            )
        return (
            "## AI 解读摘要（AI 生成，仅供参考）\n\n"
            f"> **合规提示**：本段由模型 `{result.model}` 仅基于下方已核验的结构化数据与来源标注生成{usage_txt}，"
            "不产生新增财务预测，不构成投资建议。\n"
            f"{trunc_line}\n"
            f"{result.text}\n"
        )
    return (
        "## AI 解读摘要\n\n"
        f"> {result.reason or '未启用 AI 解读，当前为纯规则报告。'}\n"
    )
