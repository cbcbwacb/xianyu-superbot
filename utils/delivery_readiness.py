"""Non-mutating automatic-delivery configuration checks.

The returned structure is safe for the dashboard: it reports counts and
actionable reasons, but never returns card contents, API credentials, cookies,
or buyer/order identifiers.
"""

import json
from typing import Any, Dict, Iterable, List


def evaluate_delivery_auth_ready(
    *,
    ws_ready: bool,
    session_ready: bool,
    token_ready: bool,
    message_stream_ready: bool,
    capabilities: Dict[str, Any],
) -> bool:
    """Require both the live message path and the Cookie signing capability."""
    return bool(
        ws_ready
        and session_ready
        and token_ready
        and message_stream_ready
        and (capabilities or {}).get("delivery_http_cookie_ready")
    )


def _has_card_content(card: Dict[str, Any]) -> bool:
    card_type = str(card.get("type") or "").strip().lower()
    if card_type == "text":
        return bool(str(card.get("text_content") or "").strip())
    if card_type == "data":
        return bool(str(card.get("data_content") or "").strip())
    if card_type == "image":
        return bool(str(card.get("image_url") or "").strip())
    if card_type in {"api", "yifan_api"}:
        config = card.get("api_config")
        return bool(config and (not isinstance(config, dict) or config))
    return False


def _item_search_text(item: Dict[str, Any]) -> str:
    return " ".join(
        str(item.get(field) or "").strip()
        for field in ("item_title", "item_detail")
        if str(item.get(field) or "").strip()
    ).lower()


def _normalize_spec_text(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "").replace("　", "")


def _item_spec_catalog(item: Dict[str, Any]) -> Dict[str, Any]:
    catalog = item.get("spec_catalog_parsed")
    if isinstance(catalog, dict):
        return catalog
    raw = item.get("spec_catalog")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def _active_item_variants(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    variants = _item_spec_catalog(item).get("variants") or []
    active = []
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        try:
            quantity = int(variant.get("quantity") or 0)
        except (TypeError, ValueError):
            quantity = 0
        specifications = variant.get("specifications") or []
        if quantity > 0 and specifications:
            active.append(variant)
    return active


def _rule_specifications(rule: Dict[str, Any], card: Dict[str, Any]) -> List[Dict[str, str]]:
    def field(name: str) -> Any:
        value = rule.get(name)
        return card.get(name) if value in (None, "") else value

    if not bool(field("is_multi_spec")):
        return []
    specs = []
    for suffix in ("", "_2"):
        name = _normalize_spec_text(field("spec_name" + suffix))
        value = _normalize_spec_text(field("spec_value" + suffix))
        if name and value:
            specs.append({"name": name, "value": value})
    return specs


def _rule_covers_variant(rule: Dict[str, Any], card: Dict[str, Any], variant: Dict[str, Any]) -> bool:
    expected = _rule_specifications(rule, card)
    actual = [
        {
            "name": _normalize_spec_text(spec.get("name")),
            "value": _normalize_spec_text(spec.get("value")),
        }
        for spec in (variant.get("specifications") or [])
        if isinstance(spec, dict) and spec.get("name") and spec.get("value")
    ]
    return bool(expected and expected == actual)


def evaluate_delivery_configuration(
    rules: Iterable[Dict[str, Any]],
    cards: Iterable[Dict[str, Any]],
    items: Iterable[Dict[str, Any]],
) -> Dict[str, Any]:
    """Return a secret-free readiness summary for configured delivery paths."""
    rule_list = list(rules or [])
    card_list = list(cards or [])
    item_list = list(items or [])
    cards_by_id = {card.get("id"): card for card in card_list}

    enabled_rules = [rule for rule in rule_list if bool(rule.get("enabled"))]
    usable_rules: List[Dict[str, Any]] = []
    matched_rule_ids = set()
    matched_item_indexes = set()
    covered_item_indexes = set()
    matched_multi_spec_item_indexes = set()
    covered_multi_spec_item_indexes = set()
    matched_rules_by_item: Dict[int, List[Any]] = {}
    reasons: List[str] = []
    warnings: List[str] = []
    missing_spec_variants: List[Dict[str, Any]] = []
    missing_spec_variant_count = 0
    ambiguous_spec_variants: List[Dict[str, Any]] = []
    ambiguous_spec_variant_count = 0
    catalog_missing_item_indexes = set()

    for rule in enabled_rules:
        card = cards_by_id.get(rule.get("card_id"))
        if not card or not bool(card.get("enabled")) or not _has_card_content(card):
            continue
        usable_rules.append(rule)
        keyword = str(rule.get("keyword") or "").strip().lower()
        if keyword:
            matched_items = [
                (index, item) for index, item in enumerate(item_list)
                if keyword in _item_search_text(item) or _item_search_text(item) in keyword
            ]
            if matched_items:
                matched_rule_ids.add(rule.get("id"))
                for item_index, item in matched_items:
                    matched_item_indexes.add(item_index)
                    matched_rules_by_item.setdefault(item_index, []).append((rule, card))
                    if bool(item.get("is_multi_spec")):
                        matched_multi_spec_item_indexes.add(item_index)
                    else:
                        covered_item_indexes.add(item_index)

    for item_index in matched_multi_spec_item_indexes:
        item = item_list[item_index]
        active_variants = _active_item_variants(item)
        if not active_variants:
            catalog_missing_item_indexes.add(item_index)
            continue
        missing_for_item = []
        ambiguous_for_item = []
        for variant in active_variants:
            covering_rules = [
                rule for rule, card in matched_rules_by_item.get(item_index, [])
                if _rule_covers_variant(rule, card, variant)
            ]
            if not covering_rules:
                missing_for_item.append(variant)
                missing_spec_variant_count += 1
                if len(missing_spec_variants) < 20:
                    missing_spec_variants.append({
                        "item_id": str(item.get("item_id") or ""),
                        "specifications": [
                            {
                                "name": str(spec.get("name") or ""),
                                "value": str(spec.get("value") or ""),
                            }
                            for spec in (variant.get("specifications") or [])
                            if isinstance(spec, dict)
                        ],
                    })
            elif len(covering_rules) > 1:
                ambiguous_for_item.append(variant)
                ambiguous_spec_variant_count += 1
                if len(ambiguous_spec_variants) < 20:
                    ambiguous_spec_variants.append({
                        "item_id": str(item.get("item_id") or ""),
                        "rule_count": len(covering_rules),
                        "specifications": [
                            {
                                "name": str(spec.get("name") or ""),
                                "value": str(spec.get("value") or ""),
                            }
                            for spec in (variant.get("specifications") or [])
                            if isinstance(spec, dict)
                        ],
                    })
        if not missing_for_item and not ambiguous_for_item:
            covered_multi_spec_item_indexes.add(item_index)
            covered_item_indexes.add(item_index)

    if not enabled_rules:
        reasons.append("没有启用的自动发货规则")
    elif not usable_rules:
        reasons.append("启用的规则没有可用卡券内容")

    if not item_list:
        reasons.append("尚未同步商品，无法确认规则能否命中")
    elif usable_rules and not matched_rule_ids:
        reasons.append("可用规则的关键词没有命中已同步商品")

    uncovered_multi_spec_item_indexes = (
        matched_multi_spec_item_indexes - covered_multi_spec_item_indexes
    )
    if uncovered_multi_spec_item_indexes:
        if catalog_missing_item_indexes:
            reasons.append("多规格商品尚未同步规格清单，无法确认发货覆盖")
        if missing_spec_variant_count:
            reasons.append(f"有 {missing_spec_variant_count} 个可售规格缺少精确发货规则")
        if ambiguous_spec_variant_count:
            reasons.append(f"有 {ambiguous_spec_variant_count} 个可售规格匹配到多条精确规则")
        warnings.append("普通规则只能用于无规格订单；已解析出规格的订单必须精确匹配规格卡片")

    pending_confirmation_count = 0
    ready = bool(usable_rules and matched_rule_ids and not uncovered_multi_spec_item_indexes)
    return {
        "ready": ready,
        "enabled_rule_count": len(enabled_rules),
        "usable_rule_count": len(usable_rules),
        "matched_rule_count": len(matched_rule_ids),
        "matched_item_count": len(matched_item_indexes),
        "fully_covered_item_count": len(covered_item_indexes),
        "uncovered_multi_spec_item_count": len(uncovered_multi_spec_item_indexes),
        "catalog_missing_item_count": len(catalog_missing_item_indexes),
        "missing_spec_variant_count": missing_spec_variant_count,
        "missing_spec_variants": missing_spec_variants,
        "ambiguous_spec_variant_count": ambiguous_spec_variant_count,
        "ambiguous_spec_variants": ambiguous_spec_variants,
        "synced_item_count": len(item_list),
        "pending_confirmation_count": pending_confirmation_count,
        "reasons": reasons,
        "warnings": warnings,
    }


def build_delivery_configuration_status(db_manager: Any, cookie_id: str, user_id: Any = None) -> Dict[str, Any]:
    """Read current delivery configuration without changing inventory or orders."""
    rules = db_manager.get_all_delivery_rules(user_id)
    cards = db_manager.get_all_cards(user_id)
    items = db_manager.get_items_by_cookie(str(cookie_id or "").strip())
    status = evaluate_delivery_configuration(rules, cards, items)

    try:
        with db_manager.lock:
            row = db_manager.conn.execute(
                """
                SELECT COUNT(*) FROM delivery_finalization_states
                WHERE cookie_id = ? AND status = 'sent'
                """,
                (str(cookie_id or "").strip(),),
            ).fetchone()
        status["pending_confirmation_count"] = int((row or [0])[0] or 0)
    except Exception:
        status["pending_confirmation_count"] = 0

    if status["pending_confirmation_count"]:
        status["reasons"].append(
            f"有 {status['pending_confirmation_count']} 个已发送但待确认发货的单元"
        )
    return status
