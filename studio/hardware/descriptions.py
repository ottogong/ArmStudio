"""Serializable fields shared by device forms, validation and Python clients."""
from copy import deepcopy


def number(low, high, default, unit, *, digits=2):
    return dict(type="int" if not digits else "float", minimum=low, maximum=high,
                default=default, unit=unit, digits=digits)


def choices(values, unit=""):
    kind = type(values[0]).__name__
    if any(isinstance(v, float) for v in values):
        kind = "float"
    result = dict(type=kind, choices=values, default=values[0], unit=unit)
    if kind in ("float", "int"):
        result.update(minimum=min(values), maximum=max(values))
    return result


def confirmations(description, params):
    """Conditional confirmations cannot be replaced by changing a label."""
    rules = description.get("confirmation", [{"prompt": "confirm_action", "field": "confirmed"}])
    return [rule for rule in rules if all(params.get(k) == v for k, v in rule.get("when", {}).items())]


def allowed(description, params):
    """A union of groups, each containing the possible values for its fields."""
    return any(all(params[k] in values for k, values in group.items())
               for group in description.get("combinations", [{}]))


def base_fields(caps, *, unit, kind, sensors, preview, modes, state_fields, limits):
    caps.update(
        axes={name: dict(kind=kind, unit=unit) for name in caps["joints"]},
        connection=dict(transport=caps["transport"], baud=caps["baud"]),
        motion_modes=modes, sensors=sensors, preview=preview, state_fields=state_fields,
        errors={code: code for code in ("communication", "permission", "busy", "timeout", "invalid",
                                       "unsupported", "confirmation", "cancelled", "port_busy", "expired",
                                       "experiment_offline")},
        limits=limits,
    )
    return deepcopy(caps)
