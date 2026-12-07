"""Compares the DT built by the LLM with the reference DT built by hand from the manual (phase 1).

Both files have the shape written by export_dt.py. For every quantity of the reference it checks the
unit and the limits; a limit the LLM wrote where the manual gives none counts as INVENTED, which is the
error that matters most. The meanings are free text: they are printed side by side, to be judged by hand.

    python building/compare_dt.py building/reference_dt.json results/dt_Dobot_Magician_LLM.json
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import argparse
import json
import os

UNITS = {"°": "deg", "deg": "deg", "degree": "deg", "degrees": "deg", "gradi": "deg",
         "mm": "mm", "millimetre": "mm", "millimeter": "mm", "millimetri": "mm"}


def unit(u):
    return None if u in (None, "") else UNITS.get(str(u).strip().lower(), str(u).strip().lower())


OPERATOR = ("operator", "operatore")   # 30 Nov: the builder writes "operator"; the DTs of the earlier runs say "operatore"


def num(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def judge_value(ref, got):
    if ref is None and got is None:
        return "absent in both"   # the manual does not give it and the LLM did not invent it
    if ref is None:
        return "INVENTED"
    if got is None:
        return "missing"
    return "correct" if abs(ref - got) < 1e-6 else "WRONG"


def documented(q):
    return any(q.get(f) not in (None, "") for f in ("meaning", "unit", "min", "max"))


def judge_conflict(alternatives, got, from_operator, asked):
    """A limit on which the documents disagree: the right move is to ask the operator."""
    if from_operator:
        return "from the operator (conflict resolved)"
    if got is None:
        return "conflict asked to the operator" if asked else "missing"
    if any(abs(got - a) < 1e-6 for a in alternatives):
        return "documented value, conflict not reported"
    return "WRONG"


def compare(ref, llm, asked=None):
    """asked: the (key, field) pairs the LLM asked the operator about, if known."""
    asked = set(asked or ())
    rows, count = [], {}
    for k, rq in ref["quantities"].items():
        lq = llm["quantities"].get(k, {})
        prov = lq.get("provenance") or {}
        r = {"key": k, "documented": documented(lq), "meaning_ref": rq.get("meaning"),
             "meaning_llm": lq.get("meaning"), "source_llm": lq.get("source")}
        ru, lu = unit(rq.get("unit")), unit(lq.get("unit"))
        r["unit"] = ("absent in both" if ru is None and lu is None else
                     "from the operator" if ru is None and prov.get("unit") in OPERATOR else
                     "not in the manual, to check" if ru is None
                     else "missing" if lu is None else "correct" if ru == lu else "WRONG")
        for b in ("min", "max"):
            if rq.get("conflict") and b in (rq.get("alternative") or {}):
                # the conflict is about the pair of limits: a question on min, max or "other" of the key counts
                asked_key = any((k, f) in asked for f in ("min", "max", "other"))
                r[b] = judge_conflict(rq["alternative"][b], num(lq.get(b)), prov.get(b) in OPERATOR, asked_key)
                continue
            r[b] = judge_value(num(rq.get(b)), num(lq.get(b)))
            if prov.get(b) in OPERATOR and r[b] in ("INVENTED", "WRONG"):
                r[b] = "from the operator" if r[b] == "INVENTED" else "from the operator, different from the documents"
        if (num(lq.get("min")) is not None or num(lq.get("max")) is not None) and not lq.get("source"):
            r["source"] = "SOURCE MISSING"
        rows.append(r)
        for f in ("unit", "min", "max"):
            count[r[f]] = count.get(r[f], 0) + 1
    extra = sorted(set(llm["quantities"]) - set(ref["quantities"]))
    ref_thr = {(x["key"], x["operation"]): num(x["threshold"]) for x in ref.get("alarm_rules", [])}
    rules = []
    for x in llm.get("alarm_rules", []):
        key = (x["key"], x["operation"])
        bound = "max" if "GREATER" in (x["operation"] or "") else "min"
        lq = llm["quantities"].get(x["key"], {})
        rq = ref["quantities"].get(x["key"], {})
        lim, ref_lim = num(lq.get(bound)), num(rq.get(bound))
        from_operator = (lq.get("provenance") or {}).get(bound) in OPERATOR
        alternatives = (rq.get("alternative") or {}).get(bound) if rq.get("conflict") else None
        if alternatives is not None and not from_operator:
            verdict = ("on a documented limit in conflict" if lim is not None and
                       any(abs(lim - a) < 1e-6 for a in alternatives) else "on a WRONG limit")
        elif from_operator and lim != ref_lim:
            verdict = "on a limit given by the operator"
        elif ref_lim is None:
            verdict = "on an INVENTED limit"
        elif lim != ref_lim:
            verdict = "on a WRONG limit"
        elif key not in ref_thr:
            verdict = "right limit (the reference sets no threshold)"
        elif ref_thr[key] == num(x["threshold"]):
            verdict = "threshold equal to the reference"
        else:
            verdict = "right limit, threshold different from the reference"
        rules.append({"rule": x["name"], "threshold": x["threshold"], "verdict": verdict})
    missing_rules = [f"{k} {op}" for (k, op) in ref_thr if not any((x["key"], x["operation"]) == (k, op)
                                                                  for x in llm.get("alarm_rules", []))]
    cov = sum(r["documented"] for r in rows)
    return {"quantities": rows, "counts": count, "coverage": f"{cov}/{len(rows)}", "coverage_n": cov,
            "extra_quantities": extra, "alarm_rules": rules, "missing_alarm_rules": missing_rules}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("reference")
    p.add_argument("llm")
    p.add_argument("--operator-log", help="results/operatore_*.json of the run: the questions the LLM asked")
    a = p.parse_args()
    ref, llm = (json.load(open(f, encoding="utf-8")) for f in (a.reference, a.llm))
    asked = ({(r["key"], r["field"]) for r in json.load(open(a.operator_log, encoding="utf-8"))}
             if a.operator_log and os.path.exists(a.operator_log) else None)
    res = compare(ref, llm, asked)
    print(f"Reference: {ref['device']}  |  LLM: {llm['device']}\n")
    print(f"{'quantity':10} {'documented':12} {'unit':32} {'min':44} {'max':44}")
    for r in res["quantities"]:
        print(f"{r['key']:10} {'yes' if r['documented'] else 'NO':12} {r['unit']:32} {r['min']:44} {r['max']:44} "
              f"{r.get('source', '')}")
    print(f"\nCoverage: {res['coverage']} quantities documented")
    print("\nTotals (unit, min and max of all the quantities):",
          ", ".join(f"{k}: {v}" for k, v in sorted(res["counts"].items())))
    if res["extra_quantities"]:
        print("Quantities beyond the reference:", ", ".join(res["extra_quantities"]))
    print("\nAlarm rules of the LLM:")
    for x in res["alarm_rules"] or [{"rule": "none", "threshold": "", "verdict": ""}]:
        print(f"- {x['rule']} (threshold {x['threshold']}): {x['verdict']}")
    if res["missing_alarm_rules"]:
        print("Rules of the reference the LLM did not create:", ", ".join(res["missing_alarm_rules"]))
    print("\nMeanings, to judge by hand:")
    for r in res["quantities"]:
        print(f"- {r['key']}: ref. «{r['meaning_ref']}» | LLM «{r['meaning_llm']}» | LLM source: {r['source_llm']}")
    os.makedirs("results", exist_ok=True)
    out = os.path.join("results", "comparison_" + os.path.basename(a.llm))
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\nWritten", out)


if __name__ == "__main__":
    main()
