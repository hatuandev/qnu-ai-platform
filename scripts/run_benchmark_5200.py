"""Parallel multi-model benchmark runner for bo_5200_cau_hoi_kiem_thu_qnu_rag_v2.xlsx.

Runs all question sheets (200_Cau_Quy_Che_2026 and Lo_01..Lo_10) against the QNU RAG
answers endpoint using per-model worker pools, independent concurrency semaphores,
cross-model failover retry (max 2 retries), append-only JSONL checkpointing (--resume),
and atomic Excel export every 100 completed rows.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backendV1"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from qnu.domains.identity.dev_gate import issue_dev_token
from qnu.platform.config import get_settings

WORKSPACE_ID = "32e8bc64252449ec9c2f4d80fd95cd70"
COLLECTION_ID = "col_7d3a6c221f5e"
RERANK_PROVIDER_ID = "prv_25f84cc3587c"

DEFAULT_INPUT = Path(r"C:\Users\AnhTuan\Downloads\bo_5200_cau_hoi_kiem_thu_qnu_rag_v2.xlsx")
DEFAULT_JSONL = ROOT_DIR / "docs" / "bao_cao" / "ket_qua_5200_cau_qnu_rag_v2.jsonl"
DEFAULT_XLSX = ROOT_DIR / "docs" / "bao_cao" / "ket_qua_5200_cau_qnu_rag_v2.xlsx"

RETRYABLE_HTTP = {429, 500, 502, 503, 504}
MAX_RETRIES = 2
EXPORT_EVERY = 100
REQUEST_TIMEOUT_S = 240.0
TOKEN_REFRESH_S = 1800.0
COOLDOWN_STREAK = 3
COOLDOWN_SECONDS = 25.0

ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

DETAIL_COLUMNS = [
    "Sheet",
    "Ma_Cau_Hoi",
    "Cau_Hoi",
    "Pham_Vi_Ky_Vong",
    "Trang_Thai_RAG_Ky_Vong",
    "Model_Ban_Dau",
    "Model_Tra_Loi",
    "http_status",
    "rag_status",
    "error_code",
    "answer",
    "citations_count",
    "elapsed_s",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "keyword_check",
]


@dataclass(frozen=True)
class ModelSpec:
    name: str
    provider_id: str
    concurrency: int
    share_pct: int


MODELS: list[ModelSpec] = [
    ModelSpec("qwen3.8-27b-q4", "prv_a9e514c10d70", concurrency=4, share_pct=30),
    ModelSpec("gemini-3.5-flash-lite", "prv_d95d035362c3", concurrency=3, share_pct=20),
    ModelSpec("gemini-3.1-flash-lite-preview", "prv_bb9393e5806d", concurrency=3, share_pct=20),
    ModelSpec("cx/gpt-6-luna", "prv_dc1c0b886ce1", concurrency=2, share_pct=15),
    ModelSpec("kr/claude-haiku-4.5", "prv_dc1a75ed8c55", concurrency=2, share_pct=15),
]
MODEL_BY_NAME = {m.name: m for m in MODELS}

# 20-slot stratified assignment pattern:
# qwen=6 (30%), gemini-3.5=4 (20%), gemini-3.1=4 (20%), luna=3 (15%), haiku=3 (15%)
SLOT_PATTERN: list[str] = [
    "qwen3.8-27b-q4",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "cx/gpt-6-luna",
    "kr/claude-haiku-4.5",
    "qwen3.8-27b-q4",
    "gemini-3.5-flash-lite",
    "qwen3.8-27b-q4",
    "gemini-3.1-flash-lite-preview",
    "cx/gpt-6-luna",
    "qwen3.8-27b-q4",
    "kr/claude-haiku-4.5",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "qwen3.8-27b-q4",
    "cx/gpt-6-luna",
    "gemini-3.5-flash-lite",
    "kr/claude-haiku-4.5",
    "qwen3.8-27b-q4",
    "gemini-3.1-flash-lite-preview",
]


@dataclass
class QuestionItem:
    order_idx: int
    sheet: str
    ma_cau_hoi: str
    cau_hoi: str
    pham_vi_ky_vong: str
    trang_thai_rag_ky_vong: str
    tu_khoa_bat_buoc: str
    tu_khoa_cam: str
    model_ban_dau: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.sheet, self.ma_cau_hoi)


@dataclass
class WorkTask:
    item: QuestionItem
    attempt: int = 0
    tried_models: set[str] = field(default_factory=set)


@dataclass
class ModelHealth:
    consecutive_errors: int = 0
    cooldown_until: float = 0.0
    total_ok: int = 0
    total_err: int = 0

    def is_cooling(self) -> bool:
        return time.monotonic() < self.cooldown_until


class TokenManager:
    def __init__(self, password: str) -> None:
        self._password = password
        self._token = ""
        self._issued_at = 0.0
        self._lock = asyncio.Lock()

    async def headers(self, *, force: bool = False) -> dict[str, str]:
        now = time.monotonic()
        if not force and self._token and (now - self._issued_at) < TOKEN_REFRESH_S:
            return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
        async with self._lock:
            now = time.monotonic()
            if force or not self._token or (now - self._issued_at) >= TOKEN_REFRESH_S:
                token, _ = issue_dev_token(self._password)
                self._token = token
                self._issued_at = now
            return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}


def _clean_text(val: Any) -> str:
    if val is None:
        return ""
    return ILLEGAL_XML_RE.sub("", str(val)).strip()


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _split_keywords(raw: str) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(";") if part.strip()]


_NEGATION_BEFORE_RE = re.compile(
    r"(?:không(?:\s+(?:phải|được|thuộc(?:\s+diện)?|áp\s+dụng|còn|có|bằng|tính|xét))?|"
    r"chưa|chẳng|trừ|thay\s+vì|chứ\s+không(?:\s+phải)?)\s*$"
)


def _is_negated_hit(ans_norm: str, kw_norm: str) -> bool:
    """Return True if every occurrence of kw_norm in ans_norm is directly negated."""
    start = 0
    found_any = False
    while True:
        idx = ans_norm.find(kw_norm, start)
        if idx == -1:
            break
        found_any = True
        prefix = ans_norm[max(0, idx - 32) : idx].rstrip(" *\"'([:")
        if not _NEGATION_BEFORE_RE.search(prefix):
            return False
        start = idx + len(kw_norm)
    return found_any


def evaluate_keyword_check(
    http_status: int,
    rag_status: str,
    expected_rag_status: str,
    answer_text: str,
    required_raw: str,
    forbidden_raw: str,
) -> str:
    if http_status != 200:
        return "ERROR"
    exp = _norm(expected_rag_status)
    got = _norm(rag_status)
    status_ok = (not exp) or (got == exp)
    ans_norm = _norm(answer_text)
    required = _split_keywords(required_raw)
    forbidden = _split_keywords(forbidden_raw)

    missing = [kw for kw in required if _norm(kw) not in ans_norm]
    hit_forbidden = [
        kw
        for kw in forbidden
        if _norm(kw) in ans_norm and not _is_negated_hit(ans_norm, _norm(kw))
    ]

    issues: list[str] = []
    if not status_ok:
        issues.append(f"STATUS({got or 'none'}!={exp})")
    if missing:
        issues.append("MISSING:" + "|".join(missing[:3]))
    if hit_forbidden:
        issues.append("FORBIDDEN:" + "|".join(hit_forbidden[:3]))
    if not issues:
        return "PASS" if (required or forbidden) else "PASS_STATUS"
    return "FAIL:" + ";".join(issues)


def load_questions(xlsx_path: Path, *, limit: int | None = None) -> list[QuestionItem]:
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    items: list[QuestionItem] = []
    order_idx = 0
    try:
        target_sheets = [
            name for name in wb.sheetnames if name == "200_Cau_Quy_Che_2026" or name.startswith("Lo_")
        ]
        for sheet_name in target_sheets:
            ws = wb[sheet_name]
            rows_iter = ws.iter_rows(values_only=True)
            header = next(rows_iter, None)
            if not header:
                continue
            col_idx = {str(h).strip(): i for i, h in enumerate(header) if h is not None}
            for row in rows_iter:
                if not row or not any(c is not None and str(c).strip() != "" for c in row):
                    continue
                ma = _clean_text(row[col_idx["Ma_Cau_Hoi"]]) if "Ma_Cau_Hoi" in col_idx else ""
                cau_hoi = _clean_text(row[col_idx["Cau_Hoi"]]) if "Cau_Hoi" in col_idx else ""
                if not ma or not cau_hoi:
                    continue
                assigned_model = SLOT_PATTERN[order_idx % len(SLOT_PATTERN)]
                items.append(
                    QuestionItem(
                        order_idx=order_idx,
                        sheet=sheet_name,
                        ma_cau_hoi=ma,
                        cau_hoi=cau_hoi,
                        pham_vi_ky_vong=_clean_text(
                            row[col_idx["Pham_Vi_Ky_Vong"]] if "Pham_Vi_Ky_Vong" in col_idx else ""
                        ),
                        trang_thai_rag_ky_vong=_clean_text(
                            row[col_idx["Trang_Thai_RAG_Ky_Vong"]]
                            if "Trang_Thai_RAG_Ky_Vong" in col_idx
                            else ""
                        ),
                        tu_khoa_bat_buoc=_clean_text(
                            row[col_idx["Tu_Khoa_Bat_Buoc"]]
                            if "Tu_Khoa_Bat_Buoc" in col_idx
                            else ""
                        ),
                        tu_khoa_cam=_clean_text(
                            row[col_idx["Tu_Khoa_Cam"]] if "Tu_Khoa_Cam" in col_idx else ""
                        ),
                        model_ban_dau=assigned_model,
                    )
                )
                order_idx += 1
                if limit is not None and len(items) >= limit:
                    return items
    finally:
        wb.close()
    return items


def load_checkpoint(jsonl_path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    records: dict[tuple[str, str], dict[str, Any]] = {}
    if not jsonl_path.exists():
        return records
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            sheet = rec.get("Sheet")
            ma = rec.get("Ma_Cau_Hoi")
            if sheet and ma:
                records[(str(sheet), str(ma))] = rec
    return records


def export_excel_atomic(
    xlsx_path: Path,
    items: list[QuestionItem],
    records: dict[tuple[str, str], dict[str, Any]],
) -> None:
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = xlsx_path.with_suffix(".xlsx.tmp")

    wb = openpyxl.Workbook()
    ws_detail = wb.active
    ws_detail.title = "Ket_Qua_Chi_Tiet"

    header_fill = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    ws_detail.append(DETAIL_COLUMNS)
    for cell in ws_detail[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # Stats accumulators per model
    stats: dict[str, dict[str, Any]] = {
        m.name: {
            "assigned": 0,
            "answered_rows": 0,
            "http_200": 0,
            "non_200": 0,
            "rag_answered": 0,
            "rag_insufficient": 0,
            "kw_pass": 0,
            "received_retry": 0,
            "pushed_retry": 0,
            "elapsed_sum": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "token_rows": 0,
        }
        for m in MODELS
    }

    for item in items:
        if item.model_ban_dau in stats:
            stats[item.model_ban_dau]["assigned"] += 1
        rec = records.get(item.key)
        if rec is None:
            continue
        row_vals = []
        for col in DETAIL_COLUMNS:
            val = rec.get(col)
            if isinstance(val, str):
                val = ILLEGAL_XML_RE.sub("", val)
                if col == "answer" and len(val) > 32000:
                    val = val[:32000] + "...[truncated]"
            row_vals.append(val)
        ws_detail.append(row_vals)

        m_init = str(rec.get("Model_Ban_Dau") or "")
        m_final = str(rec.get("Model_Tra_Loi") or m_init)
        if m_final not in stats:
            stats[m_final] = {
                "assigned": 0,
                "answered_rows": 0,
                "http_200": 0,
                "non_200": 0,
                "rag_answered": 0,
                "rag_insufficient": 0,
                "kw_pass": 0,
                "received_retry": 0,
                "pushed_retry": 0,
                "elapsed_sum": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "token_rows": 0,
            }
        st = stats[m_final]
        st["answered_rows"] += 1
        http_st = rec.get("http_status") or 0
        if http_st == 200:
            st["http_200"] += 1
        else:
            st["non_200"] += 1
        rag_st = str(rec.get("rag_status") or "")
        if rag_st == "answered":
            st["rag_answered"] += 1
        elif rag_st == "insufficient_evidence":
            st["rag_insufficient"] += 1
        if str(rec.get("keyword_check") or "").startswith("PASS"):
            st["kw_pass"] += 1
        if m_init and m_final and m_init != m_final:
            st["received_retry"] += 1
            if m_init in stats:
                stats[m_init]["pushed_retry"] += 1
        if isinstance(rec.get("elapsed_s"), (int, float)):
            st["elapsed_sum"] += float(rec["elapsed_s"])
        pt = rec.get("prompt_tokens")
        ct = rec.get("completion_tokens")
        tt = rec.get("total_tokens")
        if isinstance(pt, (int, float)):
            st["prompt_tokens"] += int(pt)
        if isinstance(ct, (int, float)):
            st["completion_tokens"] += int(ct)
        if isinstance(tt, (int, float)):
            st["total_tokens"] += int(tt)
            st["token_rows"] += 1

    ws_detail.freeze_panes = "A2"
    detail_widths = {
        "A": 22,
        "B": 14,
        "C": 55,
        "D": 18,
        "E": 20,
        "F": 28,
        "G": 28,
        "H": 12,
        "I": 20,
        "J": 28,
        "K": 70,
        "L": 14,
        "M": 12,
        "N": 14,
        "O": 16,
        "P": 14,
        "Q": 26,
    }
    for col_letter, width in detail_widths.items():
        ws_detail.column_dimensions[col_letter].width = width

    # Sheet 2: Thong_Ke_Model
    ws_stats = wb.create_sheet("Thong_Ke_Model")
    stat_headers = [
        "Model",
        "Concurrency",
        "Ty_Le_Giao_%",
        "Duoc_Giao_Ban_Dau",
        "Da_Xu_Ly_Cuoi",
        "HTTP_200",
        "Loi_Non_200",
        "Ty_Le_200_%",
        "RAG_Answered",
        "RAG_Insufficient",
        "Keyword_Pass",
        "Ty_Le_KW_Pass_%",
        "Nhan_Retry_Tu_Model_Khac",
        "Day_Retry_Sang_Model_Khac",
        "TB_Thoi_Gian_s",
        "Tong_Prompt_Tokens",
        "Tong_Completion_Tokens",
        "Tong_Tokens",
        "TB_Tokens_Moi_Cau",
    ]
    ws_stats.append(stat_headers)
    for cell in ws_stats[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    tot = {k: 0 for k in ("assigned", "answered_rows", "http_200", "non_200", "rag_answered",
                          "rag_insufficient", "kw_pass", "received_retry", "pushed_retry",
                          "prompt_tokens", "completion_tokens", "total_tokens", "token_rows")}
    tot_elapsed = 0.0

    for m in MODELS:
        st = stats[m.name]
        done_n = st["answered_rows"]
        pct_200 = round(100.0 * st["http_200"] / done_n, 2) if done_n else 0.0
        pct_kw = round(100.0 * st["kw_pass"] / st["http_200"], 2) if st["http_200"] else 0.0
        avg_s = round(st["elapsed_sum"] / done_n, 2) if done_n else 0.0
        avg_tok = round(st["total_tokens"] / st["token_rows"], 1) if st["token_rows"] else 0.0
        ws_stats.append(
            [
                m.name,
                m.concurrency,
                m.share_pct,
                st["assigned"],
                done_n,
                st["http_200"],
                st["non_200"],
                pct_200,
                st["rag_answered"],
                st["rag_insufficient"],
                st["kw_pass"],
                pct_kw,
                st["received_retry"],
                st["pushed_retry"],
                avg_s,
                st["prompt_tokens"],
                st["completion_tokens"],
                st["total_tokens"],
                avg_tok,
            ]
        )
        for k in tot:
            tot[k] += st[k]
        tot_elapsed += st["elapsed_sum"]

    tot_done = tot["answered_rows"]
    ws_stats.append(
        [
            "TONG_CONG",
            sum(m.concurrency for m in MODELS),
            100,
            tot["assigned"],
            tot_done,
            tot["http_200"],
            tot["non_200"],
            round(100.0 * tot["http_200"] / tot_done, 2) if tot_done else 0.0,
            tot["rag_answered"],
            tot["rag_insufficient"],
            tot["kw_pass"],
            round(100.0 * tot["kw_pass"] / tot["http_200"], 2) if tot["http_200"] else 0.0,
            tot["received_retry"],
            tot["pushed_retry"],
            round(tot_elapsed / tot_done, 2) if tot_done else 0.0,
            tot["prompt_tokens"],
            tot["completion_tokens"],
            tot["total_tokens"],
            round(tot["total_tokens"] / tot["token_rows"], 1) if tot["token_rows"] else 0.0,
        ]
    )
    bold_font = Font(bold=True)
    for cell in ws_stats[ws_stats.max_row]:
        cell.font = bold_font
    ws_stats.freeze_panes = "A2"
    for col_idx in range(1, len(stat_headers) + 1):
        letter = openpyxl.utils.get_column_letter(col_idx)
        ws_stats.column_dimensions[letter].width = 28 if col_idx == 1 else 18

    wb.save(tmp_path)
    wb.close()
    os.replace(tmp_path, xlsx_path)


def extract_error_code(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return f"http_{resp.status_code}"
    if isinstance(body, dict):
        return str(
            body.get("code") or body.get("error_code") or body.get("detail") or f"http_{resp.status_code}"
        )[:120]
    return f"http_{resp.status_code}"


class BenchmarkRunner:
    def __init__(
        self,
        items: list[QuestionItem],
        jsonl_path: Path,
        xlsx_path: Path,
        resume: bool,
        base_url: str,
        token_mgr: TokenManager,
    ) -> None:
        self.items = items
        self.jsonl_path = jsonl_path
        self.xlsx_path = xlsx_path
        self.resume = resume
        self.base_url = base_url
        self.token_mgr = token_mgr

        self.records: dict[tuple[str, str], dict[str, Any]] = {}
        self.queues: dict[str, asyncio.PriorityQueue[tuple[int, int, WorkTask]]] = {
            m.name: asyncio.PriorityQueue() for m in MODELS
        }
        self._seq = 0
        self.semaphores: dict[str, asyncio.Semaphore] = {
            m.name: asyncio.Semaphore(m.concurrency) for m in MODELS
        }
        self.health: dict[str, ModelHealth] = {m.name: ModelHealth() for m in MODELS}
        self.write_lock = asyncio.Lock()
        self.export_lock = asyncio.Lock()
        self.done_event = asyncio.Event()

        self.total_pending = 0
        self.completed_now = 0
        self.ok_now = 0
        self.err_now = 0
        self.retried_now = 0
        self.started_at = time.monotonic()

    def choose_fallback_model(self, tried: set[str]) -> str | None:
        candidates = [m for m in MODELS if m.name not in tried]
        if not candidates:
            return None
        # Prefer healthy (non-cooling), lowest consecutive errors, smallest queue depth / concurrency ratio
        candidates.sort(
            key=lambda m: (
                1 if self.health[m.name].is_cooling() else 0,
                self.health[m.name].consecutive_errors,
                self.queues[m.name].qsize() / max(1, m.concurrency),
                -m.concurrency,
            )
        )
        return candidates[0].name

    async def call_once(
        self, client: httpx.AsyncClient, model: ModelSpec, item: QuestionItem
    ) -> tuple[int, dict[str, Any] | None, str, float]:
        url = f"{self.base_url}/workspaces/{WORKSPACE_ID}/collections/{COLLECTION_ID}/answers"
        payload = {
            "question": item.cau_hoi,
            "top_k": 8,
            "candidate_k": 50,
            "rrf_k": 60,
            "retrieval_mode": "hybrid_rerank",
            "rerank_provider_id": RERANK_PROVIDER_ID,
            "scope_resolution": "explicit",
            "context_window": 1,
            "context_max_bytes": 72000,
            "temperature": 0.1,
            "semantic_cache": False,
            "provider_id": model.provider_id,
        }
        t0 = time.perf_counter()
        try:
            headers = await self.token_mgr.headers()
            resp = await client.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_S)
            if resp.status_code == 401:
                headers = await self.token_mgr.headers(force=True)
                resp = await client.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_S)
            elapsed = round(time.perf_counter() - t0, 2)
            if resp.status_code == 200:
                return 200, resp.json(), "", elapsed
            return resp.status_code, None, extract_error_code(resp), elapsed
        except httpx.TimeoutException:
            return 504, None, "client_timeout", round(time.perf_counter() - t0, 2)
        except httpx.HTTPError as exc:
            return 503, None, f"http_client_error:{type(exc).__name__}", round(time.perf_counter() - t0, 2)

    async def record_result(self, rec: dict[str, Any]) -> None:
        should_export = False
        async with self.write_lock:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            with self.jsonl_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
            self.records[(rec["Sheet"], rec["Ma_Cau_Hoi"])] = rec
            self.completed_now += 1
            if rec["http_status"] == 200:
                self.ok_now += 1
            else:
                self.err_now += 1
            total_done_all = len(self.records)
            if self.completed_now % 25 == 0 or self.completed_now == self.total_pending:
                elapsed_all = max(0.1, time.monotonic() - self.started_at)
                rate = self.completed_now / elapsed_all
                rem = self.total_pending - self.completed_now
                eta_min = (rem / rate / 60.0) if rate > 0 else 0.0
                q_sizes = {m.name.split("/")[-1][:10]: self.queues[m.name].qsize() for m in MODELS}
                print(
                    f"[PROGRESS] run={self.completed_now}/{self.total_pending} "
                    f"(total_saved={total_done_all}/{len(self.items)}) | "
                    f"200={self.ok_now} err={self.err_now} retries={self.retried_now} | "
                    f"rate={rate:.2f} q/s | ETA={eta_min:.1f}m | queues={q_sizes}",
                    flush=True,
                )
            if self.completed_now % EXPORT_EVERY == 0:
                should_export = True
            if self.completed_now >= self.total_pending:
                self.done_event.set()

        if should_export:
            async with self.export_lock:
                snapshot = dict(self.records)
                await asyncio.to_thread(export_excel_atomic, self.xlsx_path, self.items, snapshot)
                print(f"[EXPORT] Atomic Excel checkpoint written ({len(snapshot)} rows) -> {self.xlsx_path}", flush=True)

    async def _enqueue(self, model_name: str, task: WorkTask, *, priority: int = 1) -> None:
        self._seq += 1
        await self.queues[model_name].put((priority, self._seq, task))

    async def worker(self, client: httpx.AsyncClient, model: ModelSpec, worker_id: int) -> None:
        q = self.queues[model.name]
        sem = self.semaphores[model.name]
        h = self.health[model.name]
        while not (self.done_event.is_set() and q.empty()):
            try:
                _, _, task = await asyncio.wait_for(q.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue

            if h.is_cooling():
                wait_s = min(5.0, max(0.2, h.cooldown_until - time.monotonic()))
                await asyncio.sleep(wait_s)

            async with sem:
                http_status, data, error_code, elapsed_s = await self.call_once(client, model, task.item)

            if http_status == 200 and data is not None:
                h.consecutive_errors = 0
                h.total_ok += 1
                trace = data.get("trace") or {}
                ans_text = str(data.get("answer") or data.get("message") or "")
                rag_status = str(data.get("status") or "")
                rec = {
                    "Sheet": task.item.sheet,
                    "Ma_Cau_Hoi": task.item.ma_cau_hoi,
                    "Cau_Hoi": task.item.cau_hoi,
                    "Pham_Vi_Ky_Vong": task.item.pham_vi_ky_vong,
                    "Trang_Thai_RAG_Ky_Vong": task.item.trang_thai_rag_ky_vong,
                    "Model_Ban_Dau": task.item.model_ban_dau,
                    "Model_Tra_Loi": model.name,
                    "http_status": 200,
                    "rag_status": rag_status,
                    "error_code": "",
                    "answer": ans_text,
                    "citations_count": len(data.get("sources") or []),
                    "elapsed_s": elapsed_s,
                    "prompt_tokens": trace.get("prompt_tokens"),
                    "completion_tokens": trace.get("completion_tokens"),
                    "total_tokens": trace.get("total_tokens"),
                    "keyword_check": evaluate_keyword_check(
                        200,
                        rag_status,
                        task.item.trang_thai_rag_ky_vong,
                        ans_text,
                        task.item.tu_khoa_bat_buoc,
                        task.item.tu_khoa_cam,
                    ),
                }
                await self.record_result(rec)
                q.task_done()
                continue

            # Failure path
            h.consecutive_errors += 1
            h.total_err += 1
            if h.consecutive_errors >= COOLDOWN_STREAK and http_status in (429, 503, 504):
                h.cooldown_until = time.monotonic() + COOLDOWN_SECONDS

            tried = set(task.tried_models) | {model.name}
            retryable = http_status in RETRYABLE_HTTP or (
                http_status == 422
                and any(k in error_code for k in ("context_budget", "chat_output_truncated"))
            )
            if retryable and task.attempt < MAX_RETRIES:
                fallback = self.choose_fallback_model(tried)
                if fallback is None and len(MODELS) == 1:
                    fallback = model.name
                if fallback is not None:
                    self.retried_now += 1
                    await self._enqueue(
                        fallback,
                        WorkTask(item=task.item, attempt=task.attempt + 1, tried_models=tried),
                        priority=0,
                    )
                    q.task_done()
                    continue

            # Final failure (non-retryable or retries exhausted)
            rec = {
                "Sheet": task.item.sheet,
                "Ma_Cau_Hoi": task.item.ma_cau_hoi,
                "Cau_Hoi": task.item.cau_hoi,
                "Pham_Vi_Ky_Vong": task.item.pham_vi_ky_vong,
                "Trang_Thai_RAG_Ky_Vong": task.item.trang_thai_rag_ky_vong,
                "Model_Ban_Dau": task.item.model_ban_dau,
                "Model_Tra_Loi": model.name,
                "http_status": http_status,
                "rag_status": "",
                "error_code": error_code,
                "answer": "",
                "citations_count": 0,
                "elapsed_s": elapsed_s,
                "prompt_tokens": None,
                "completion_tokens": None,
                "total_tokens": None,
                "keyword_check": "ERROR",
            }
            await self.record_result(rec)
            q.task_done()

    async def run(self, *, batch_size: int | None = None) -> None:
        if self.resume:
            self.records = load_checkpoint(self.jsonl_path)
        else:
            if self.jsonl_path.exists():
                self.jsonl_path.unlink()
            self.records = {}

        done_ok_keys = {k for k, rec in self.records.items() if rec.get("http_status") == 200}
        all_pending = [it for it in self.items if it.key not in done_ok_keys]
        pending = all_pending[:batch_size] if batch_size is not None else all_pending
        self.total_pending = len(pending)

        print(
            f"[START] total_questions={len(self.items)} | resumed_ok={len(done_ok_keys)} | "
            f"batch={self.total_pending} (total_remaining={len(all_pending)}) | "
            f"models={[(m.name, m.concurrency, m.share_pct) for m in MODELS]}",
            flush=True,
        )

        if self.total_pending == 0:
            await asyncio.to_thread(export_excel_atomic, self.xlsx_path, self.items, dict(self.records))
            print(f"[DONE] All {len(self.items)} questions already HTTP 200. Exported -> {self.xlsx_path}", flush=True)
            return

        for item in pending:
            await self._enqueue(item.model_ban_dau, WorkTask(item=item), priority=1)

        limits = httpx.Limits(max_connections=32, max_keepalive_connections=20)
        async with httpx.AsyncClient(limits=limits) as client:
            workers = [
                asyncio.create_task(self.worker(client, m, wid))
                for m in MODELS
                for wid in range(m.concurrency)
            ]
            await self.done_event.wait()
            await asyncio.gather(*workers)

        await asyncio.to_thread(export_excel_atomic, self.xlsx_path, self.items, dict(self.records))
        self.print_summary()

    def print_summary(self) -> None:
        total_wall = round(time.monotonic() - self.started_at, 2)
        total_saved = len(self.records)
        ok_all = sum(1 for r in self.records.values() if r.get("http_status") == 200)
        err_all = total_saved - ok_all
        kw_pass_all = sum(
            1 for r in self.records.values() if str(r.get("keyword_check") or "").startswith("PASS")
        )
        print("\n" + "=" * 78)
        print(
            f"[FINAL SUMMARY] saved={total_saved}/{len(self.items)} | HTTP_200={ok_all} | "
            f"NON_200={err_all} | KW_PASS={kw_pass_all} | wall={total_wall}s"
        )
        print(f"  JSONL: {self.jsonl_path}")
        print(f"  XLSX : {self.xlsx_path}")
        by_model: dict[str, list[dict[str, Any]]] = {m.name: [] for m in MODELS}
        err_codes: dict[str, int] = {}
        for r in self.records.values():
            m = str(r.get("Model_Tra_Loi") or "unknown")
            by_model.setdefault(m, []).append(r)
            if r.get("http_status") != 200:
                ec = f"{r.get('http_status')}:{r.get('error_code')}"
                err_codes[ec] = err_codes.get(ec, 0) + 1
        for m_name, recs in by_model.items():
            n = len(recs)
            ok = sum(1 for r in recs if r.get("http_status") == 200)
            avg_s = round(sum(float(r.get("elapsed_s") or 0) for r in recs) / n, 2) if n else 0.0
            toks = [int(r["total_tokens"]) for r in recs if isinstance(r.get("total_tokens"), (int, float))]
            tot_tok = sum(toks)
            avg_tok = round(tot_tok / len(toks), 1) if toks else 0.0
            print(
                f"  - {m_name:30s}: n={n:4d} | 200={ok:4d} | err={n-ok:3d} | "
                f"avg_s={avg_s:5.2f}s | total_tok={tot_tok:,} | avg_tok={avg_tok}"
            )
        if err_codes:
            print("  Remaining error breakdown:", err_codes)
        print("=" * 78, flush=True)


def _acquire_single_instance_lock(jsonl_path: Path):
    lock_path = jsonl_path.with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+b")
    fh.seek(0)
    if os.name == "nt":
        import msvcrt

        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            fh.close()
            raise SystemExit(f"Another benchmark runner is already holding {lock_path}") from exc
    else:
        import fcntl

        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            raise SystemExit(f"Another benchmark runner is already holding {lock_path}") from exc
    return fh


async def amain() -> None:
    parser = argparse.ArgumentParser(description="Run 5,200-question parallel multi-model QNU RAG benchmark.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--jsonl", type=Path, default=DEFAULT_JSONL)
    parser.add_argument("--xlsx", type=Path, default=DEFAULT_XLSX)
    parser.add_argument("--resume", action="store_true", help="Skip questions already HTTP 200 in JSONL.")
    parser.add_argument("--limit", type=int, default=None, help="Optional cap on number of questions (for smoke test).")
    parser.add_argument("--batch-size", type=int, default=None, help="Run only the next N pending questions.")
    parser.add_argument("--only-model", type=str, default=None, help="Run exclusively on one model name from MODELS.")
    parser.add_argument("--concurrency", type=int, default=None, help="Override concurrency when --only-model is set.")
    parser.add_argument("--base-url", type=str, default=None)
    args = parser.parse_args()

    if args.only_model:
        if args.only_model not in MODEL_BY_NAME:
            raise SystemExit(f"Unknown --only-model={args.only_model!r}; choices: {list(MODEL_BY_NAME)}")
        base_spec = MODEL_BY_NAME[args.only_model]
        only_spec = ModelSpec(
            name=base_spec.name,
            provider_id=base_spec.provider_id,
            concurrency=args.concurrency or base_spec.concurrency,
            share_pct=100,
        )
        MODELS[:] = [only_spec]
        MODEL_BY_NAME.clear()
        MODEL_BY_NAME[only_spec.name] = only_spec
        SLOT_PATTERN[:] = [only_spec.name]

    lock_fh = _acquire_single_instance_lock(args.jsonl)
    try:
        settings = get_settings()
        base_url = args.base_url or f"http://127.0.0.1:8002{settings.API_PREFIX}"
        token_mgr = TokenManager(settings.DEV_ACCESS_PASSWORD)
        items = load_questions(args.input, limit=args.limit)
        runner = BenchmarkRunner(
            items=items,
            jsonl_path=args.jsonl,
            xlsx_path=args.xlsx,
            resume=args.resume,
            base_url=base_url,
            token_mgr=token_mgr,
        )
        await runner.run(batch_size=args.batch_size)
    finally:
        lock_fh.close()


if __name__ == "__main__":
    asyncio.run(amain())
