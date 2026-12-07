"""Normalize the public, non-secret portion of Xianyu SKU selector data."""

from typing import Any, Dict, List


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def normalize_sku_selector_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return a stable SKU catalog without raw platform response data.

    The catalog intentionally retains only specification labels, selector IDs,
    inventory counts and displayed prices.  Cookie, token, tracking and seller
    identity fields are never copied into the stored item metadata.
    """
    data = (payload or {}).get("data") or {}
    components = data.get("components") or []

    component_data: Dict[str, Any] = {}
    for component in components:
        if not isinstance(component, dict):
            continue
        render = _clean_text(component.get("render"))
        if render:
            component_data[render] = component.get("data")

    raw_dimensions = component_data.get("specificationInfo") or []
    dimensions: List[Dict[str, Any]] = []
    value_lookup: List[Dict[str, str]] = []
    for raw_dimension in raw_dimensions:
        if not isinstance(raw_dimension, dict):
            continue
        name = _clean_text(raw_dimension.get("specificationName"))
        values = []
        lookup = {}
        for raw_value in raw_dimension.get("specificationList") or []:
            if not isinstance(raw_value, dict):
                continue
            value_id = _clean_text(raw_value.get("id"))
            value = _clean_text(raw_value.get("value") or raw_value.get("vaule"))
            if not value_id or not value:
                continue
            values.append({"id": value_id, "value": value})
            lookup[value_id] = value
        if name and values:
            dimensions.append({"name": name, "values": values})
            value_lookup.append(lookup)

    raw_sku_info = data.get("skuInfo") or {}
    variants: List[Dict[str, Any]] = []
    if isinstance(raw_sku_info, dict):
        for path, raw_variant in raw_sku_info.items():
            if not isinstance(raw_variant, dict):
                continue
            selector_ids = [_clean_text(value) for value in str(path or "").split("#")]
            specifications = []
            for index, selector_id in enumerate(selector_ids):
                if index >= len(dimensions) or not selector_id:
                    continue
                value = value_lookup[index].get(selector_id)
                if value:
                    specifications.append({
                        "name": dimensions[index]["name"],
                        "id": selector_id,
                        "value": value,
                    })
            if len(specifications) != len(dimensions):
                continue
            try:
                quantity = int(raw_variant.get("quantity") or 0)
            except (TypeError, ValueError):
                quantity = 0
            variants.append({
                "path": _clean_text(path),
                "specifications": specifications,
                "quantity": max(0, quantity),
                "price": _clean_text(raw_variant.get("skuPrice")),
            })

    return {
        "dimensions": dimensions,
        "variants": variants,
        "active_variant_count": sum(1 for variant in variants if variant["quantity"] > 0),
    }

