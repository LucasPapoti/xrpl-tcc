"""N07: observação rápida (passo 6) e teste de tolerância a falhas (passo 7) da rede privada.

Uso:
  python observa_privada.py observa <segundos> <saida.json>
  python observa_privada.py falha <saida.json>
Consulta server_info nas portas admin 5311-5315 (127.0.0.1). O teste de falha para/religa validadores chamando
redes/scripts/rede-privada.sh na distro pistis-privada. Não usa a distro pistis-xrpld.
"""
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

import requests

PORTS = {i: 5310 + i for i in range(1, 6)}  # admin (server_state real: proposing; a porta publica mostra "full")
_P = Path(__file__).resolve().with_name("rede-privada.sh")  # ao lado deste script
SCRIPT = f"/mnt/{_P.drive[0].lower()}{_P.as_posix()[2:]}"  # caminho visto pelo WSL


def info(i):
    try:
        r = requests.post(f"http://127.0.0.1:{PORTS[i]}", json={"method": "server_info", "params": [{}]}, timeout=3)
        return r.json()["result"]["info"]
    except Exception as e:  # nó parado ou ocupado
        return {"error": type(e).__name__}


def snap():
    out = {}
    for i in PORTS:
        x = info(i)
        if "error" in x:
            out[i] = {"up": False}
            continue
        vl = x.get("validated_ledger") or {}
        out[i] = {"up": True, "state": x.get("server_state"), "seq": vl.get("seq"), "hash": vl.get("hash"),
                  "quorum": x.get("validation_quorum"), "peers": x.get("peers"),
                  "converge_s": (x.get("last_close") or {}).get("converge_time_s"),
                  "proposers": (x.get("last_close") or {}).get("proposers"),
                  "complete": x.get("complete_ledgers")}
    return out


def ref_seq(s):
    seqs = [v["seq"] for v in s.values() if v.get("up") and v.get("seq")]
    return max(seqs) if seqs else None


def observe(seconds, label="", period=0.25):
    """Amostra os 5 nós; registra o instante em que o maior seq validado muda."""
    t_end = time.time() + seconds
    changes, samples, last = [], [], None
    while time.time() < t_end:
        t = time.time()
        s = snap()
        seq = ref_seq(s)
        if seq != last:
            changes.append({"t": round(t, 3), "seq": seq})
            last = seq
        samples.append({"t": round(t, 3), "snap": s})
        time.sleep(max(0, period - (time.time() - t)))
    iv = [round(b["t"] - a["t"], 3) for a, b in zip(changes, changes[1:])
          if a["seq"] and b["seq"] and b["seq"] == a["seq"] + 1]
    conv = [v["converge_s"] for smp in samples for v in smp["snap"].values() if v.get("converge_s") is not None]
    summary = {"label": label, "seconds": seconds, "first_seq": changes[0]["seq"] if changes else None,
               "last_seq": last, "advanced": (last or 0) - (changes[0]["seq"] or 0) if changes else 0,
               "intervals_s": iv,
               "interval_median_s": statistics.median(iv) if iv else None,
               "interval_min_s": min(iv) if iv else None, "interval_max_s": max(iv) if iv else None,
               "converge_time_s_median": statistics.median(conv) if conv else None,
               "final": samples[-1]["snap"] if samples else None}
    print(json.dumps({k: v for k, v in summary.items() if k not in ("final", "intervals_s")}))
    return summary


def same_hash(s):
    up = {i: (v["seq"], v["hash"]) for i, v in s.items() if v.get("up")}
    return up


def rp(*args):
    t = time.time()
    p = subprocess.run(["wsl.exe", "-d", "pistis-privada", "-u", "root", "-e", "/bin/bash", SCRIPT, *args],
                       capture_output=True, text=True, timeout=120)
    print("rede-privada.sh", *args, "->", p.stdout.strip(), p.stderr.strip())
    return {"cmd": " ".join(args), "t_start": round(t, 3), "t_end": round(time.time(), 3), "stdout": p.stdout.strip()}


def wait_until(pred, timeout, period=0.25):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = snap()
        if pred(s):
            return round(time.time() - t0, 3), s
        time.sleep(period)
    return None, snap()


def payment(lls_offset=None, url="http://127.0.0.1:5301"):
    os.environ["PISTIS_JSON_RPC_URL"] = url
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # raiz do xrpl-tcc
    os.chdir(Path(__file__).resolve().parents[2])  # raiz do xrpl-tcc
    from tests.utils import common
    from xrpl.core.binarycodec import encode
    tx = {"TransactionType": "Payment", "Destination": common.address("depositante"), "Amount": "1000000"}
    if lls_offset is not None:
        tx["LastLedgerSequence"] = common.rpc("ledger_current")["ledger_current_index"] + lls_offset
    signed = common.sign_transaction(tx, common.wallet("genesis"))
    t0 = time.time()
    res = common.rpc("submit", tx_blob=encode(signed))
    return {"t_submit": round(t0, 3), "engine_result": res.get("engine_result"), "hash": res["tx_json"]["hash"],
            "LastLedgerSequence": signed["LastLedgerSequence"], "Sequence": signed["Sequence"]}, common


def tx_status(common, h):
    r = common.rpc("tx", transaction=h)
    return {"validated": r.get("validated"), "result": (r.get("meta") or {}).get("TransactionResult"),
            "ledger_index": r.get("ledger_index"), "error": r.get("error")}


def wait_tx(common, h, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = tx_status(common, h)
        if st["validated"]:
            st["wait_s"] = round(time.time() - t0, 3)
            return st
        time.sleep(0.1)
    st = tx_status(common, h)
    st["wait_s"] = None
    return st


def falha(out):
    R = {"t0": round(time.time(), 3)}
    R["baseline"] = observe(30, "5/5")
    R["baseline_hashes"] = same_hash(snap())

    R["stop_v5"] = rp("stop", "5")
    R["after_v5"] = observe(30, "4/5 (v5 parado)")
    p, common = payment()
    p["status"] = wait_tx(common, p["hash"], 60)
    R["tx_with_4of5"] = p

    R["stop_v4"] = rp("stop", "4")
    R["after_v4"] = observe(40, "3/5 (v4 e v5 parados)")
    stalled_seq = R["after_v4"]["last_seq"]
    p1, common = payment()            # sem LastLedgerSequence curto (padrão +1000)
    p2, _ = payment(lls_offset=4)     # LastLedgerSequence curto
    R["tx_pending_default_lls"] = p1
    R["tx_pending_short_lls"] = p2
    R["during_stall"] = observe(40, "3/5 com transações pendentes")
    R["tx_pending_default_lls"]["status_during_stall"] = tx_status(common, p1["hash"])
    R["tx_pending_short_lls"]["status_during_stall"] = tx_status(common, p2["hash"])

    R["start_v4"] = rp("start", "4")
    t_start4 = R["start_v4"]["t_start"]
    dt, s = wait_until(lambda s: (ref_seq(s) or 0) > (stalled_seq or 0), 300)
    R["recovery_validation_s_from_start_v4"] = round(time.time() - t_start4, 3) if dt is not None else None
    R["recovery_snapshot"] = s
    R["tx_pending_default_lls"]["status_after"] = wait_tx(common, p1["hash"], 60)
    R["tx_pending_short_lls"]["status_after"] = wait_tx(common, p2["hash"], 30)
    dt4, s4 = wait_until(lambda s: s[4].get("state") == "proposing", 300)
    R["v4_proposing_s_from_start"] = round(time.time() - t_start4, 3) if dt4 is not None else None

    R["start_v5"] = rp("start", "5")
    t_start5 = R["start_v5"]["t_start"]
    dt5, s5 = wait_until(lambda s: s[5].get("state") == "proposing", 300)
    R["v5_proposing_s_from_start"] = round(time.time() - t_start5, 3) if dt5 is not None else None
    R["final"] = observe(20, "5/5 após religar")
    R["final_hashes"] = same_hash(snap())
    Path(out).write_text(json.dumps(R, indent=2), encoding="utf-8")
    print("OK ->", out)


if __name__ == "__main__":
    if sys.argv[1] == "observa":
        res = observe(float(sys.argv[2]), "observa")
        res["hashes"] = same_hash(snap())
        Path(sys.argv[3]).write_text(json.dumps(res, indent=2), encoding="utf-8")
    elif sys.argv[1] == "falha":
        falha(sys.argv[2])
