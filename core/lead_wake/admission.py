"""Capacity only. Callers still own access, budget, Stop and durable completion."""


def configured_split(env, lead):
    """Explicit staging trial. Capacity never grants access or starts a worker."""
    flag = env.get("MINIMOI_SPLIT_ADMISSION", "0")
    if flag == "0":
        return False
    if (flag != "1" or lead not in ("mc", "cos")
            or env.get("MINIMOI_ENV") != "staging"
            or env.get("MINIMOI_ROLE") != "standby"
            or env.get("PARTNERSHIP_ENVIRONMENT") != "dev"
            or env.get(lead.upper() + "_HELPER_RETURN") != "1"):
        raise RuntimeError("split admission requires a staging helper return")
    if lead == "cos" and (env.get("COS_LEAD_WAKE") != "1" or env.get("COS_STORE_ENVIRONMENT") != "dev"):
        raise RuntimeError("split admission requires a development CoS lane")
    if lead == "mc" and env.get("MINIMOI_MC_TOOLS_ENV", "dev") != "dev":
        raise RuntimeError("split admission refuses production MC tools")
    return True


def resources(conversation_id, *, review):
    """Both stores enforce one writer per conversation and one per work class."""
    if not isinstance(conversation_id, str) or not conversation_id.strip() or type(review) is not bool:
        raise ValueError("explicit conversation and work class required")
    return ("conversation:" + conversation_id, "review" if review else "interactive")


def confer_locks(conversation_id, *, review):
    """CoS split flock. Same chat stays exclusive. Review stays one class.

    Interactive Confer on different conversations may overlap (T10g). MC ledger
    still uses ``resources`` / SQL class claims; this does not widen MC.
    """
    conversation, work = resources(conversation_id, review=review)
    if review:
        return (conversation, work)
    return (conversation,)


def conflicts(active, conversation_id, *, review):
    requested = resources(conversation_id, review=review)
    for entry in active:
        held = resources(entry["conversation_id"], review=entry["kind"] == "lead_review")
        if not set(requested).isdisjoint(held):
            return entry
    return None
