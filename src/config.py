import logging
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
LOG = logging.getLogger("vdp.config")

CREDENTIAL_KEYS = ("FMP_API_KEY", "FRED_API_KEY", "OLLAMA_API_KEY", "SEC_USER_AGENT")
ALLOWED_SETTING_KEYS = set(CREDENTIAL_KEYS) | {"OLLAMA_BASE_URL", "OLLAMA_MODEL"}


@dataclass(frozen=True)
class Settings:
    root: Path
    sec_rps: int
    fmp_daily_limit: int
    model: str
    base_url: str
    credentials: dict[str, str] = field(repr=False)
    warnings: tuple[str, ...] = ()

    @property
    def db(self):
        return self.root / "data" / "research.sqlite3"


def _parse_int_setting(
    raw, name: str, default: int, *, min_val: int, max_val: int | None = None
) -> tuple[int, str | None]:
    if raw is None or str(raw).strip() == "":
        return default, None
    text = str(raw).strip()
    try:
        val = int(text)
    except ValueError:
        msg = f".env 中 {name}={text!r} 不是有效整数，已回退安全默认值 {default}"
        LOG.warning(msg)
        return default, msg
    if val < min_val or (max_val is not None and val > max_val):
        bounds = f"{min_val}–{max_val}" if max_val is not None else f"≥{min_val}"
        msg = f".env 中 {name}={val} 超出允许范围（{bounds}），已回退安全默认值 {default}"
        LOG.warning(msg)
        return default, msg
    return val, None


def load(root=ROOT):
    root = Path(root)
    env_path = root / ".env"
    values = {}
    warnings: list[str] = []
    if env_path.is_file():
        try:
            values = dotenv_values(env_path, interpolate=False)
        except Exception as exc:
            msg = f".env 读取失败（{type(exc).__name__}），已使用默认配置"
            LOG.warning(msg)
            warnings.append(msg)
    rps, rps_warn = _parse_int_setting(values.get("SEC_RPS"), "SEC_RPS", 5, min_val=1, max_val=10)
    limit, lim_warn = _parse_int_setting(
        values.get("FMP_DAILY_LIMIT"), "FMP_DAILY_LIMIT", 250, min_val=1
    )
    if rps_warn:
        warnings.append(rps_warn)
    if lim_warn:
        warnings.append(lim_warn)
    return Settings(
        root,
        rps,
        limit,
        values.get("OLLAMA_MODEL") or "glm-5.3-flash",
        values.get("OLLAMA_BASE_URL") or "https://ollama.com/v1",
        {key: values.get(key) or "" for key in CREDENTIAL_KEYS},
        tuple(warnings),
    )


def save_credentials(changes, clear=(), root=ROOT):
    import os
    import re
    import tempfile

    from dotenv import set_key

    root = Path(root)
    if (
        not isinstance(changes, dict)
        or not isinstance(clear, (tuple, list))
        or not (set(changes) | set(clear)) <= ALLOWED_SETTING_KEYS
    ):
        raise ValueError("配置项不正确")
    updates = {}
    for key, raw in changes.items():
        if not isinstance(raw, str) or len(raw) > 512 or not raw.isprintable():
            raise ValueError("请检查输入，不能包含换行或控制字符")
        if not raw.isascii():
            if key == "SEC_USER_AGENT":
                raise ValueError(
                    "SEC 联系信息仅支持英文姓名与邮箱（美国 SEC 规定 HTTP User-Agent 不可含中文），例如：ZhangSan you@example.com"
                )
            raise ValueError("请检查输入，不能包含中文或非 ASCII 字符")
        value = raw.strip()
        if not value:
            continue
        if key == "SEC_USER_AGENT":
            if not re.fullmatch(r"[^@]+\s+[^\s@]+@[^\s@]+\.[^\s@]+", value):
                raise ValueError("SEC 请填写英文名称、空格和联系邮箱")
        elif key == "OLLAMA_BASE_URL":
            if not re.fullmatch(r"https?://[^\s]+", value):
                raise ValueError("AI 接口 Base URL 须以 http:// 或 https:// 开头")
        elif key == "OLLAMA_MODEL":
            if not re.fullmatch(r"[a-zA-Z0-9._:/-]+", value):
                raise ValueError("模型名称格式不正确")
        elif not re.fullmatch(r"[a-zA-Z0-9._~+/=:-]+", value):
            raise ValueError("请检查密钥中是否含有空格或多余字符")
        updates[key] = value
    for key in clear:
        if key in updates:
            raise ValueError("同一项不能同时更新和清除")
        updates[key] = ""
    if not updates:
        raise ValueError("请先填写或选择清除一项配置")
    path = root / ".env"
    with tempfile.NamedTemporaryFile(
        dir=root, delete=False, mode="w", encoding="utf8"
    ) as fp:
        tmp = Path(fp.name)
        if path.exists():
            fp.write(path.read_text(encoding="utf8"))
    try:
        for key, value in updates.items():
            set_key(tmp, key, value)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
