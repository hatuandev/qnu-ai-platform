"""Sandbox Deterministic Calculator and Python Expression Evaluator (Slice 5).

Provides a secure, read-only, AST-based mathematical and conditional evaluator
without I/O or unsafe code execution (no eval/exec).
Strictly adheres to AGENTS.md and RULE_REASONING_PROMPTS_SPEC.md:
- Precondition validation (e.g. evidence ratio >= 80%).
- Strict missing variables handling (keeps None, strictly FORBIDS defaulting to 0).
- Pure arithmetic evaluation with division-by-zero and DoS protection.
"""

from __future__ import annotations

import ast
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from qnu.platform.errors import AppException

_ALLOWED_FUNCTIONS: dict[str, Any] = {
    "min": min,
    "max": max,
    "round": round,
    "abs": abs,
    "sum": sum,
}

_MAX_POWER_EXPONENT = 10
_MAX_POWER_BASE = 10000


class CalculationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    formula: str = Field(..., min_length=1, max_length=500)
    variables: dict[str, float | int | None] = Field(default_factory=dict)
    preconditions: list[str] = Field(default_factory=list)
    rounding: int | None = Field(default=2, ge=0, le=10)


class CalculationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["success", "missing_variables", "precondition_failed", "error"]
    formula: str
    evaluated_value: float | int | bool | None = None
    formatted_result: str | None = None
    missing_variables: list[str] = Field(default_factory=list)
    failed_precondition: str | None = None
    error: str | None = None
    trace: dict[str, Any] = Field(default_factory=dict)


class _SafeEvaluator:
    def __init__(self, variables: dict[str, float | int | None]) -> None:
        self.variables = variables

    def extract_names(self, node: ast.AST) -> set[str]:
        names: set[str] = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and child.id not in _ALLOWED_FUNCTIONS:
                names.add(child.id)
        return names

    def eval_node(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.eval_node(node.body)

        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, bool)):
                return node.value
            raise ValueError(f"Kiểu dữ liệu hằng số không được hỗ trợ: {type(node.value).__name__}")

        if isinstance(node, ast.Name):
            if node.id in _ALLOWED_FUNCTIONS:
                return _ALLOWED_FUNCTIONS[node.id]
            if node.id in self.variables:
                val = self.variables[node.id]
                if val is None:
                    raise KeyError(node.id)
                return val
            raise KeyError(node.id)

        if isinstance(node, ast.UnaryOp):
            operand = self.eval_node(node.operand)
            if isinstance(node.op, ast.UAdd):
                return +operand
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.Not):
                return not operand
            raise ValueError(f"Toán tử một ngôi không được hỗ trợ: {type(node.op).__name__}")

        if isinstance(node, ast.BinOp):
            left = self.eval_node(node.left)
            right = self.eval_node(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                if right == 0:
                    raise ZeroDivisionError("Lỗi chia cho 0.")
                return left / right
            if isinstance(node.op, ast.FloorDiv):
                if right == 0:
                    raise ZeroDivisionError("Lỗi chia cho 0.")
                return left // right
            if isinstance(node.op, ast.Mod):
                if right == 0:
                    raise ZeroDivisionError("Lỗi chia cho 0.")
                return left % right
            if isinstance(node.op, ast.Pow):
                if abs(right) > _MAX_POWER_EXPONENT or abs(left) > _MAX_POWER_BASE:
                    raise ValueError("Số mũ hoặc cơ số vượt quá giới hạn an toàn.")
                return left**right
            raise ValueError(f"Toán tử hai ngôi không được hỗ trợ: {type(node.op).__name__}")

        if isinstance(node, ast.Compare):
            left = self.eval_node(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = self.eval_node(comparator)
                if isinstance(op, ast.Lt) and not (left < right):
                    return False
                if isinstance(op, ast.LtE) and not (left <= right):
                    return False
                if isinstance(op, ast.Gt) and not (left > right):
                    return False
                if isinstance(op, ast.GtE) and not (left >= right):
                    return False
                if isinstance(op, ast.Eq) and left != right:
                    return False
                if isinstance(op, ast.NotEq) and left == right:
                    return False
                left = right
            return True

        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(bool(self.eval_node(v)) for v in node.values)
            if isinstance(node.op, ast.Or):
                return any(bool(self.eval_node(v)) for v in node.values)
            raise ValueError(f"Toán tử logic không được hỗ trợ: {type(node.op).__name__}")

        if isinstance(node, ast.Call):
            func = self.eval_node(node.func)
            if func not in _ALLOWED_FUNCTIONS.values():
                raise ValueError("Chỉ được gọi các hàm toán học an toàn (min, max, round, abs, sum).")
            args = [self.eval_node(arg) for arg in node.args]
            return func(*args)

        raise ValueError(f"Thành phần cú pháp không được phép: {type(node).__name__}")


def evaluate_expression(request: CalculationRequest) -> CalculationResult:
    """Safely and deterministically evaluates an expression with variables and preconditions.

    Invariants:
    1. If any variable is missing or None, NEVER default to 0; return status="missing_variables".
    2. Check all preconditions first; if any fails, return status="precondition_failed".
    3. Return exact rounded/formatted float string.
    """
    clean_formula = request.formula.strip()
    evaluator = _SafeEvaluator(request.variables)

    # 1. Parse formula
    try:
        parsed_formula = ast.parse(clean_formula, mode="eval")
    except SyntaxError as exc:
        return CalculationResult(
            status="error",
            formula=clean_formula,
            error=f"Cú pháp công thức không hợp lệ: {exc.msg}",
        )

    # 2. Check missing variables across formula and preconditions
    required_names = evaluator.extract_names(parsed_formula)
    parsed_preconditions: list[tuple[str, ast.Expression]] = []

    for precond in request.preconditions:
        clean_precond = precond.strip()
        if not clean_precond:
            continue
        try:
            parsed_pre = ast.parse(clean_precond, mode="eval")
            parsed_preconditions.append((clean_precond, parsed_pre))
            required_names.update(evaluator.extract_names(parsed_pre))
        except SyntaxError as exc:
            return CalculationResult(
                status="error",
                formula=clean_formula,
                error=f"Cú pháp điều kiện tiên quyết không hợp lệ '{clean_precond}': {exc.msg}",
            )

    missing = sorted(
        name for name in required_names if name not in request.variables or request.variables[name] is None
    )
    if missing:
        return CalculationResult(
            status="missing_variables",
            formula=clean_formula,
            missing_variables=missing,
            error=f"Chưa đủ điều kiện tính toán: thiếu giá trị cho các biến: {', '.join(missing)}.",
            trace={"required_variables": sorted(required_names), "missing": missing},
        )

    # 3. Evaluate preconditions
    for precond_str, parsed_pre in parsed_preconditions:
        try:
            pre_res = evaluator.eval_node(parsed_pre)
            if not bool(pre_res):
                return CalculationResult(
                    status="precondition_failed",
                    formula=clean_formula,
                    failed_precondition=precond_str,
                    error=f"Không thỏa điều kiện tiên quyết: {precond_str}.",
                    trace={"failed_precondition": precond_str},
                )
        except Exception as exc:
            return CalculationResult(
                status="error",
                formula=clean_formula,
                error=f"Lỗi kiểm tra điều kiện tiên quyết '{precond_str}': {exc}",
            )

    # 4. Evaluate main formula
    try:
        raw_val = evaluator.eval_node(parsed_formula)
    except ZeroDivisionError:
        return CalculationResult(
            status="error",
            formula=clean_formula,
            error="Lỗi chia cho 0 trong công thức tính.",
        )
    except Exception as exc:
        return CalculationResult(
            status="error",
            formula=clean_formula,
            error=f"Lỗi thực thi công thức: {exc}",
        )

    # 5. Format result
    if isinstance(raw_val, float):
        if request.rounding is not None:
            val = round(raw_val, request.rounding)
            formatted = f"{val:.{request.rounding}f}".rstrip("0").rstrip(".") if "." in f"{val:.{request.rounding}f}" else str(val)
        else:
            val = raw_val
            formatted = str(val)
    elif isinstance(raw_val, (int, bool)):
        val = raw_val
        formatted = str(val)
    else:
        val = raw_val
        formatted = str(raw_val)

    return CalculationResult(
        status="success",
        formula=clean_formula,
        evaluated_value=val,
        formatted_result=formatted,
        trace={
            "variables_used": {k: request.variables.get(k) for k in sorted(required_names)},
            "preconditions_checked": len(parsed_preconditions),
        },
    )


_DATE_SLASH_RE = re.compile(r"\b\d{1,2}/\d{1,2}/(?:19|20)\d{2}\b|\b\d{1,5}/(?:19|20)\d{2}\b")
_PURE_ARITH_RE = re.compile(r"^[\d\s()+\-*/.]+$")
_HAS_ARITH_OP_RE = re.compile(r"(?:\d|\))\s*[+\-*/]\s*(?:\d|\()")
_ARITH_TERM = r"[\(\[]*\s*\d(?:[\d.,]*\d)?%?\s*[\)\]]*"
_ARITH_OP = r"(?:\s*[+\-×*÷/]\s*|\s+[xX]\s+)"
_SYMBOLIC_CHAIN_RE = re.compile(
    r"(?<![/\w])"
    rf"((?:{_ARITH_TERM}(?:{_ARITH_OP}{_ARITH_TERM})+)"
    rf"(?:\s*=\s*(?:{_ARITH_TERM}(?:{_ARITH_OP}{_ARITH_TERM})*))+)"
)
_HEADLINE_CLAIM_RE = re.compile(
    r"(?:tổng\s+(?:số|cộng|tiền)(?:\s+[^\n.;:]{1,85})?|"
    r"điểm\s+ưu\s+tiên\s+thực\s+hưởng(?:\s+[^\n.;:]{1,85})?|"
    r"kết\s+quả\s+(?:cuối\s+cùng|tính\s+toán)(?:\s+[^\n.;:]{1,65})?|"
    r"(?:năng\s+lực\s+đào\s+tạo\s+tối\s+đa|mức\s+(?:vượt|tăng|giảm)\s+tối\s+đa)(?:\s+[^\n.;:]{1,85})?)"
    r"\s+(?:là|bằng)\s+(\d[\d.,]*%?)(?=\s|$|[.,;)])",
    re.IGNORECASE,
)
_PAREN_CLAIM_RE = re.compile(
    r"(?:là|bằng|=)\s*\*{0,2}(\d[\d.,]*)\*{0,2}"
    r"(?:\s+[^\d()=\n.;:]{1,35})?\s*"
    r"\(\s*(?:tính\s+bằng\s+|tức\s+là\s+|do\s+|với\s+|theo\s+phép\s+tính\s+)?([^()\n]{3,180})\)",
    re.IGNORECASE,
)
_VN_OP_PREFIX_RE = re.compile(
    r"(\d[\d.,]*)\s+(?:[^\d\s(),.;:=+\-×*÷/]+\s+){0,4}"
    r"(nhân(?:\s+với)?|chia(?:\s+cho)?|cộng(?:\s+với)?|trừ(?:\s+đi)?)\b",
    re.IGNORECASE,
)
_VN_NUM_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _parse_vn_number(raw: str) -> float | None:
    token = raw.strip().rstrip(".,;:")
    if not token:
        return None
    is_percent = token.endswith("%")
    if is_percent:
        token = token[:-1].strip().rstrip(".,;:")
        if not token:
            return None
    if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", token):
        token = token.replace(".", "")
    elif re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", token):
        token = token.replace(",", "")
    elif "," in token and "." not in token:
        token = token.replace(",", ".")
    elif "." in token and "," in token:
        if token.rfind(",") > token.rfind("."):
            token = token.replace(".", "").replace(",", ".")
        else:
            token = token.replace(",", "")
    try:
        val = float(token)
        return val / 100.0 if is_percent else val
    except ValueError:
        return None


def _normalize_vn_numbers_in_expr(expr: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        val = _parse_vn_number(match.group(0))
        if val is None:
            return match.group(0)
        return str(int(val)) if val.is_integer() else str(val)

    return _VN_NUM_TOKEN_RE.sub(_repl, expr)


def _eval_pure_arithmetic(expr: str) -> tuple[str, float] | None:
    cleaned = (
        expr.replace("×", "*")
        .replace("÷", "/")
        .replace("−", "-")
        .replace("–", "-")
        .replace("[", "(")
        .replace("]", ")")
    )
    cleaned = re.sub(r"(\d)\s*[xX]\s*(\d)", r"\1 * \2", cleaned)
    cleaned = _normalize_vn_numbers_in_expr(cleaned).strip()
    cleaned = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", cleaned)
    if not cleaned or not _PURE_ARITH_RE.fullmatch(cleaned) or not _HAS_ARITH_OP_RE.search(cleaned):
        return None
    try:
        tree = ast.parse(cleaned, mode="eval")
        val = _SafeEvaluator({}).eval_node(tree)
    except Exception:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return cleaned, float(val)


def _normalize_verbalized_expr(raw_expr: str) -> str:
    text = raw_expr.strip().rstrip(".,;:")
    text = re.sub(r"\*{1,2}", "", text)
    # Collapse optional unit nouns between numbers and Vietnamese operators,
    # e.g. "4 Giáo sư nhân với 8 cộng với 6 Tiến sĩ nhân với 3" -> "4 * 8 + 6 * 3".
    text = _VN_OP_PREFIX_RE.sub(r"\1 \2", text)
    text = re.sub(r"\bnhân(?:\s+với)?\b", "*", text, flags=re.IGNORECASE)
    text = re.sub(r"\bchia(?:\s+cho)?\b", "/", text, flags=re.IGNORECASE)
    text = re.sub(r"\bcộng(?:\s+với)?\b", "+", text, flags=re.IGNORECASE)
    text = re.sub(r"\btrừ(?:\s+đi)?\b", "-", text, flags=re.IGNORECASE)
    # Strip trailing unit words after the final number (e.g. "nghiên cứu sinh", "điểm").
    text = re.sub(r"(\d[\d.,]*\s*\)?)\s+[^\d\s()+\-×*÷/=]+(?:\s+[^\d\s()+\-×*÷/=]+){0,4}$", r"\1", text)
    return text.strip()


def _numbers_match(expected: float, claimed: float) -> bool:
    tolerance = max(0.015, abs(expected) * 1e-4)
    return abs(expected - claimed) <= tolerance


def _format_clean_number(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def find_arithmetic_mismatches(text: str) -> list[dict[str, str]]:
    """Detect explicit symbolic or verbalized arithmetic claims whose result disagrees with Python AST."""
    if not text:
        return []
    # Strip markdown bold/italic markers so "**48**" parses cleanly as "48".
    plain = re.sub(r"\*{1,2}", "", text)
    mismatches: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    # 1. Explicit symbolic equation chains: e.g. "(4 × 8) + (6 × 3) = 48"
    verified_chains: list[tuple[int, str, float, list[float]]] = []
    for match in _SYMBOLIC_CHAIN_RE.finditer(plain):
        chain = match.group(1)
        if _DATE_SLASH_RE.search(chain):
            continue
        parts = [p.strip() for p in chain.split("=") if p.strip()]
        if len(parts) < 2:
            continue
        first_eval = _eval_pure_arithmetic(parts[0])
        if first_eval is None:
            continue
        formula, expected = first_eval
        chain_valid = True
        for seg in parts[1:]:
            seg_eval = _eval_pure_arithmetic(seg)
            if seg_eval is not None:
                claimed = seg_eval[1]
            else:
                claimed = _parse_vn_number(seg)
            if claimed is None:
                chain_valid = False
                break
            if not _numbers_match(expected, claimed):
                chain_valid = False
                key = (formula, _format_clean_number(claimed))
                if key not in seen:
                    seen.add(key)
                    mismatches.append(
                        {
                            "formula": formula,
                            "claimed": _format_clean_number(claimed),
                            "expected": _format_clean_number(expected),
                        }
                    )
                break
        if chain_valid:
            verified_chains.append(
                (match.start(), formula, expected, _extract_ast_numeric_leaves(formula))
            )

    # 1b. Detect opening headline conclusion contradicting the final verified calculation
    #     (e.g., "tổng số ... là 39. ... Tổng cộng: 16 + 30 + 27 = 73" or
    #     "Điểm ưu tiên thực hưởng ... là 0,15 điểm. ... 0,50 x 0,75 = 0,375").
    if verified_chains and not mismatches:
        first_eq_start = verified_chains[0][0]
        _, final_formula, final_expected, _ = verified_chains[-1]
        all_operands = [v for _, _, _, leaves in verified_chains for v in leaves]
        all_results = [exp for _, _, exp, _ in verified_chains]
        all_results.extend(round(exp, 2) for _, _, exp, _ in verified_chains)
        opening = plain[:first_eq_start]
        for hmatch in _HEADLINE_CLAIM_RE.finditer(opening):
            claimed = _parse_vn_number(hmatch.group(1))
            if claimed is None:
                continue
            if _numbers_match(final_expected, claimed):
                continue
            if any(_numbers_match(op, claimed) for op in all_operands):
                continue
            if any(_numbers_match(res, claimed) for res in all_results):
                continue
            key = (f"headline:{final_formula}", _format_clean_number(claimed))
            if key not in seen:
                seen.add(key)
                mismatches.append(
                    {
                        "formula": final_formula,
                        "claimed": _format_clean_number(claimed),
                        "expected": _format_clean_number(final_expected),
                    }
                )

    # 2. Claimed total followed by parenthetical verbalized/symbolic calculation:
    #    e.g. "là 48 (tính bằng 4 Giáo sư nhân với 8 cộng với 6 Tiến sĩ nhân với 3)"
    for match in _PAREN_CLAIM_RE.finditer(text):
        claimed = _parse_vn_number(match.group(1))
        if claimed is None:
            continue
        inner = match.group(2).strip()
        if "=" in inner or _DATE_SLASH_RE.search(inner):
            continue
        normalized = _normalize_verbalized_expr(inner)
        evaluated = _eval_pure_arithmetic(normalized)
        if evaluated is None:
            continue
        formula, expected = evaluated
        if not _numbers_match(expected, claimed):
            key = (formula, _format_clean_number(claimed))
            if key not in seen:
                seen.add(key)
                mismatches.append(
                    {
                        "formula": formula,
                        "claimed": _format_clean_number(claimed),
                        "expected": _format_clean_number(expected),
                    }
                )

    return mismatches


def _extract_ast_numeric_leaves(expr: str) -> list[float]:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return []
    leaves: list[float] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            leaves.append(float(node.value))
    return leaves


def _extract_ast_subexpression_values(expr: str) -> list[float]:
    """Return exact values of the root and all binary sub-expressions (e.g. 4*8=32, 6*3=18, 32+18=50)."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return []
    evaluator = _SafeEvaluator({})
    values: list[float] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp):
            try:
                val = evaluator.eval_node(node)
            except (ValueError, ZeroDivisionError, KeyError, TypeError):
                val = None
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                values.append(float(val))
    return values


def verified_equation_results(text: str, allowed_inputs: list[float]) -> list[float]:
    """Return verified intermediate and final numeric results from explicit equations in `text`
    whose input operands are ALL grounded in `allowed_inputs` (plus 100 for percentages).

    Never accepts ungrounded operands or incorrect arithmetic.
    """
    if not text or not allowed_inputs:
        return []
    plain = re.sub(r"\*{1,2}", "", text)
    results: list[float] = []

    def _is_grounded(val: float) -> bool:
        if val == 100.0:
            return True
        return any(abs(val - a) <= max(1e-6, abs(a) * 1e-4) for a in allowed_inputs)

    for match in _SYMBOLIC_CHAIN_RE.finditer(plain):
        chain = match.group(1)
        if _DATE_SLASH_RE.search(chain):
            continue
        parts = [p.strip() for p in chain.split("=") if p.strip()]
        if len(parts) < 2:
            continue
        first_eval = _eval_pure_arithmetic(parts[0])
        if first_eval is None:
            continue
        formula, expected = first_eval
        leaves = _extract_ast_numeric_leaves(formula)
        if not leaves or not all(_is_grounded(v) for v in leaves):
            continue
        # Verify every subsequent segment in the chain matches `expected`.
        all_valid = True
        for seg in parts[1:]:
            seg_eval = _eval_pure_arithmetic(seg)
            claimed = seg_eval[1] if seg_eval is not None else _parse_vn_number(seg)
            if claimed is None or not _numbers_match(expected, claimed):
                all_valid = False
                break
        if all_valid:
            results.append(expected)
            results.extend(_extract_ast_subexpression_values(formula))
    return results


def verify_answer_arithmetic(draft) -> None:
    """Reject drafts containing deterministically wrong arithmetic so the repair pass corrects them."""
    if getattr(draft, "status", None) != "answered":
        return
    issues: list[dict[str, Any]] = []
    for idx, stmt in enumerate(getattr(draft, "statements", None) or []):
        text = getattr(stmt, "text", None) or ""
        for item in find_arithmetic_mismatches(text):
            issues.append({"path": ["statements", idx, "text"], "type": "arithmetic_mismatch", **item})
    if issues:
        exc = AppException(
            "Câu trả lời chứa phép tính số học sai kết quả.",
            code="answer_arithmetic_invalid",
            status_code=502,
            title="Phản hồi mô hình sai phép tính",
        )
        exc.validation_issues = issues[:10]
        raise exc
