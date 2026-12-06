"""任务处理函数注册表 + FakeLLM。

生产接入：把 FakeLLM 换成 app/llm.py 里的 OpenAI 兼容网关客户端（SAI_LLM_BASE_URL 指向客户内网网关），
处理函数的签名与返回值不变，任务表与接口都不用改。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol

from .errors import ErrorCode, SAIError

ProgressReporter = Callable[[int], Awaitable[None]]


@dataclass
class HandlerContext:
    """一个任务的处理上下文。progress 只写 0–100 的整数。"""

    task_id: uuid.UUID
    org_id: uuid.UUID
    subject_type: str
    subject_id: uuid.UUID
    input: dict[str, Any]
    progress: ProgressReporter
    task_type: str = ""


class LLMClient(Protocol):
    async def complete(self, prompt: str, *, max_tokens: int = 512) -> dict[str, Any]: ...


class FakeLLM:
    """确定性假模型：同一 prompt 永远给同一段输出，可注入延迟与故障。

    input.fake_llm 支持：
      delay_seconds: 模拟耗时（测试把任务时限调小就能造出 TIMEOUT）
      behavior:      "ok" | "error"（抛异常）| "hang"（永不返回，用于验证超时兜底）
    """

    def __init__(self, delay_seconds: float = 0.0, behavior: str = "ok", seed: str = "") -> None:
        self.delay_seconds = delay_seconds
        self.behavior = behavior
        self.seed = seed

    @classmethod
    def from_input(cls, payload: dict[str, Any]) -> "FakeLLM":
        cfg = (payload or {}).get("fake_llm") or {}
        return cls(
            delay_seconds=float(cfg.get("delay_seconds", 0.0)),
            behavior=str(cfg.get("behavior", "ok")),
            seed=json.dumps(payload, sort_keys=True, ensure_ascii=False),
        )

    async def complete(self, prompt: str, *, max_tokens: int = 512) -> dict[str, Any]:
        if self.behavior == "error":
            raise SAIError(ErrorCode.HANDLER_ERROR, "fake model rejected the prompt", 502)
        if self.behavior == "hang":
            await asyncio.sleep(3600)
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        digest = hashlib.sha256((self.seed + prompt).encode("utf-8")).hexdigest()[:12]
        return {
            "model": "fake-llm-v1",
            "prompt_sha256_12": digest,
            "text": f"[fake-llm:{digest}] {prompt.strip()[:120]}",
            "usage": {"prompt_tokens": len(prompt) // 4, "completion_tokens": max_tokens // 8},
        }


def _pick(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in payload and payload[key] not in (None, ""):
            return payload[key]
    return default


async def handle_lead_score(ctx: HandlerContext, llm: LLMClient) -> dict[str, Any]:
    """招商线索评分：按客户画像给 0–100 分与理由。"""
    await ctx.progress(15)
    company = _pick(ctx.input, "company_name", "company", default="未命名企业")
    industry = _pick(ctx.input, "industry", default="未标注行业")
    headcount = int(_pick(ctx.input, "headcount", default=0) or 0)
    await ctx.progress(40)
    llm_out = await llm.complete(f"给这家会员企业做招商匹配评分：{company} / {industry} / {headcount} 人")
    base = 55 + min(headcount, 400) // 10
    score = max(0, min(100, base))
    await ctx.progress(85)
    return {
        "score": score,
        "bucket": "A" if score >= 80 else ("B" if score >= 60 else "C"),
        "reasons": [f"行业：{industry}", f"规模：{headcount} 人", "假模型摘要见 llm.text"],
        "llm": llm_out,
    }


async def handle_outreach_draft(ctx: HandlerContext, llm: LLMClient) -> dict[str, Any]:
    """招商触达文案草稿（邮件/微信两版）。"""
    await ctx.progress(20)
    company = _pick(ctx.input, "company_name", "company", default="贵司")
    hook = _pick(ctx.input, "hook", default="产业资源对接")
    llm_out = await llm.complete(f"为 {company} 写一段招商触达开场白，切入点是{hook}")
    await ctx.progress(80)
    return {
        "subject": f"{company}｜{hook}对接意向",
        "body_markdown": f"您好，\n\n{llm_out['text']}\n\n——会员空间招商组",
        "channel": _pick(ctx.input, "channel", default="email"),
        "llm": llm_out,
    }


async def handle_company_brief(ctx: HandlerContext, llm: LLMClient) -> dict[str, Any]:
    """会员企业一页纸简报。"""
    await ctx.progress(10)
    notes = _pick(ctx.input, "notes", default="")
    llm_out = await llm.complete(f"把以下走访记录整理成一页纸简报：{notes[:400]}")
    await ctx.progress(70)
    bullets = [line.strip("-• ") for line in str(notes).splitlines() if line.strip()][:5]
    await ctx.progress(90)
    return {"headline": llm_out["text"], "bullets": bullets, "llm": llm_out}


HANDLERS: dict[str, Callable[[HandlerContext, LLMClient], Awaitable[dict[str, Any]]]] = {
    "lead_score": handle_lead_score,
    "outreach_draft": handle_outreach_draft,
    "company_brief": handle_company_brief,
}

# 处理完进人工复核队列的任务类型 → review_level 记 human，状态落 in_review 而不是 succeeded。
REVIEW_REQUIRED = {"outreach_draft": "human"}
DEFAULT_REVIEW_LEVEL = "auto"


def review_level_for(task_type: str) -> str:
    return REVIEW_REQUIRED.get(task_type, DEFAULT_REVIEW_LEVEL)
