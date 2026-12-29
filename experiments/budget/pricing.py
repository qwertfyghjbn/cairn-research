"""冻结的平价 token 价格；Decimal 避免额度竞争中的浮点误差。"""

from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone, timedelta

DEEPSEEK_TABLE = {
    "version": "deepseek-official-20261003-v1", "kind": "deepseek-cache-period-v1",
    "model_id": "deepseek-flash", "currency": "USD", "context_bound": 1048576,
    "verified_utc": "2026-10-03T00:00:00+00:00", "expires_utc": "2026-10-04T00:00:00+00:00",
    "peak": {"cache_hit": "0.006", "cache_miss": "0.3", "output": "1.2"},
    "off_peak": {"cache_hit": "0.003", "cache_miss": "0.15", "output": "0.6"},
    "peak_rule": "Mon-Fri UTC [01,04),[06,10), excluding Chinese public holidays",
    "sources": ["https://api-docs.deepseek.com/quick_start/pricing/",
                "https://api-docs.deepseek.com/api/create-chat-completion/",
                "https://api-docs.deepseek.com/quick_start/token_usage/",
                "https://api-docs.deepseek.com/guides/kv_cache/"],
}

# 新合同独立版本；旧表与旧运行证据保持不变。
DEEPSEEK_ROUND1_TABLE = {
    **DEEPSEEK_TABLE,
    "version": "deepseek-official-20261004-round1-v1",
    "verified_utc": "2026-10-04T00:46:21.689321+00:00",
    "expires_utc": "2026-10-05T00:46:21.689321+00:00",
}

# 2026-10-04 起个人研究协议：价格表不再自动过期，仅被重新核验后的新版本取代。
# 费率与 round1 核验值相同；重新核验由批次后账单核对触发，不再是每日仪式。
# 带 expires_utc 的历史表保持原语义，旧运行证据的含义不变。
DEEPSEEK_STABLE_TABLE = {
    **DEEPSEEK_ROUND1_TABLE,
    "version": "deepseek-official-20261004-stable-v1",
    "expires_utc": None,
}


class FlatPrice:
    def __init__(self, table):
        if set(table) != {"version", "model_id", "currency", "input_usd_per_million", "output_usd_per_million"} or table["currency"] != "USD":
            raise ValueError("仅支持冻结的 USD input/output 平价表")
        self.table = dict(table)
        try:
            self.input_rate = Decimal(str(table["input_usd_per_million"])) / 1_000_000
            self.output_rate = Decimal(str(table["output_usd_per_million"])) / 1_000_000
        except InvalidOperation as exc:
            raise ValueError("价格无效") from exc
        if any(not rate.is_finite() or rate < 0 for rate in (self.input_rate, self.output_rate)):
            raise ValueError("价格必须为有限非负数")

    def amount(self, input_tokens, output_tokens):
        return self.input_rate * input_tokens + self.output_rate * output_tokens


class DeepSeekPrice:
    """官方缓存/分时合同。预留一律 peak 全 miss；账单未取得时不声称精确账单。

    结算按实际 cache hit/miss 与 output 计费。调用区间与工作日 UTC
    [01,04) 或 [06,10) 相交则整段用峰时费率，否则用谷时费率。
    不因缺公众假日日历或跨时段而拒结。
    缓存异常、缺 usage、价格表失效或间隔超过 5 分钟仍保留全额预留。
    """
    def __init__(self, table):
        if table not in (DEEPSEEK_TABLE, DEEPSEEK_ROUND1_TABLE, DEEPSEEK_STABLE_TABLE):
            raise ValueError("DeepSeek 价格必须匹配已核验的完整官方合同")
        self.table = dict(table)
        self.input_rate = Decimal(table["peak"]["cache_miss"]) / 1_000_000
        self.output_rate = Decimal(table["peak"]["output"]) / 1_000_000

    def amount(self, input_tokens, output_tokens):
        return self.input_rate * input_tokens + self.output_rate * output_tokens

    def valid_at(self, stamp):
        # expires_utc 为 null 的 stable 表无上界；历史表保持原有效期语义。
        end = self.table["expires_utc"]
        return self.table["verified_utc"] <= stamp and (end is None or stamp < end)

    def settlement(self, usage, start, end):
        if not usage or not self.valid_at(start) or not self.valid_at(end):
            return None, "usage_or_price_validity_unknown"
        details = usage.get("details", {})
        hit, miss = details.get("prompt_cache_hit_tokens"), details.get("prompt_cache_miss_tokens")
        cached = details.get("prompt_tokens_details", {})
        if "prompt_cache_hit_tokens" not in details and "prompt_cache_miss_tokens" not in details:
            # 实验室网关经常只回 prompt/completion。整段输入按 cache miss 结算，
            # 不再因此留住全额预留。字段在但类型或加总不对时仍保留预留。
            tokens = usage.get("input_tokens")
            if type(tokens) is not int or tokens < 0:
                return None, "cache_usage_unknown"
            hit, miss = 0, tokens
        elif (any(type(v) is not int or v < 0 for v in (hit, miss))
                or hit + miss != usage["input_tokens"] or not isinstance(cached, dict)
                or ("cached_tokens" in cached and (type(cached["cached_tokens"]) is not int or cached["cached_tokens"] != hit))):
            return None, "cache_usage_unknown"
        a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
        if b < a or b - a > timedelta(minutes=5):
            return None, "billing_interval_unknown"
        peak = self._overlaps_weekday_peak(a, b)
        rate = self.table["peak"] if peak else self.table["off_peak"]
        label = "peak" if peak else "off_peak"
        amount = (Decimal(rate["cache_hit"]) * hit + Decimal(rate["cache_miss"]) * miss
                  + Decimal(rate["output"]) * usage["output_tokens"]) / 1_000_000
        return amount, f"provider_usage_{label}_tariff; invoice_unverified"

    def _overlaps_weekday_peak(self, start, end):
        day = start.replace(hour=0, minute=0, second=0, microsecond=0)
        while day <= end:
            if day.weekday() < 5:
                for low, high in ((1, 4), (6, 10)):
                    if start < day + timedelta(hours=high) and end >= day + timedelta(hours=low):
                        return True
            day += timedelta(days=1)
        return False


def price_for(table):
    return DeepSeekPrice(table) if table.get("kind") == "deepseek-cache-period-v1" else FlatPrice(table)
