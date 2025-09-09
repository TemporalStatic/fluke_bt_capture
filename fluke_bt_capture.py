#!/usr/bin/env python3
from __future__ import annotations
import os, sys, time, json, re, argparse, base64
from typing import Dict, Optional, List, Tuple
import uuid
import csv
import datetime
import serial
from serial.tools import list_ports
from collections import OrderedDict
from contextlib import suppress

# =========================
# Serial / device detection
# =========================

VID_PID_ALLOWLIST = [
    ("0x0403", "0x6001", "FTDI FT232R / Fluke BT5xx cable"),  # BT510 confirmed
]
PREF_VIDS = {vp[0] for vp in VID_PID_ALLOWLIST}
PREF_PIDS = {vp[1] for vp in VID_PID_ALLOWLIST}

BAUDRATE = 9600
READ_TIMEOUT = 0.40
WRITE_TIMEOUT = 2.0
CMD_TIMEOUT = 8.0
REMOTE_WAIT_MAX = 120.0

DMM_KEYS_ORDER = ["battery", "vdc", "vac", "ripple"]

PROFILE_LIST_RE = re.compile(
    r"""^\s*
        (?P<idx>\d+)\s+
        (?P<created>\d{2}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s+
        (?P<edited>\d{2}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s+
        (?P<size>\d+)\s+
        (?P<name>.+?)\s*$
    """, re.X
)

def port_signature(p) -> Dict[str, Optional[str]]:
    return {
        "device": getattr(p, "device", None),
        "name": getattr(p, "name", None),
        "description": getattr(p, "description", None),
        "hwid": getattr(p, "hwid", None),
        "manufacturer": getattr(p, "manufacturer", None),
        "product": getattr(p, "product", None),
        "serial_number": getattr(p, "serial_number", None),
        "vid": f"0x{p.vid:04X}" if getattr(p, "vid", None) is not None else None,
        "pid": f"0x{p.pid:04X}" if getattr(p, "pid", None) is not None else None,
        "location": getattr(p, "location", None),
        "interface": getattr(p, "interface", None),
    }

def pretty_print_port(sig: Dict[str, Optional[str]]) -> None:
    print("Detected serial device:")
    print(f"  Device       : {sig.get('device')}")
    print(f"  Description  : {sig.get('description')}")
    print(f"  Manufacturer : {sig.get('manufacturer')}")
    print(f"  Product      : {sig.get('product')}")
    print(f"  SerialNumber : {sig.get('serial_number')}")
    print(f"  VID:PID      : {sig.get('vid')}:{sig.get('pid')}")
    print(f"  HWID         : {sig.get('hwid')}")
    if sig.get("location") or sig.get("interface"):
        print(f"  Location/IF  : {sig.get('location')} / {sig.get('interface')}")

def is_usb_serial(sig: dict) -> bool:
    vid, pid = sig.get("vid"), sig.get("pid")
    if vid and pid:
        return True
    dev = (sig.get("device") or "").lower()
    if dev.startswith("/dev/ttyusb") or dev.startswith("/dev/ttyacm"):
        return True
    desc = " ".join(filter(None, [sig.get("description"), sig.get("product") or ""])).upper()
    return "USB" in desc

def device_key(sig: dict) -> str:
    return sig.get("hwid") or sig.get("device") or repr(sig)

def rank_port(sig: dict) -> int:
    score = 0
    vid, pid = sig.get("vid"), sig.get("pid")
    manuf = (sig.get("manufacturer") or "").upper()
    prod  = (sig.get("product") or "").upper()
    desc  = (sig.get("description") or "").upper()
    dev   = (sig.get("device") or "").lower()
    for av, ap, _label in VID_PID_ALLOWLIST:
        if vid == av and pid == ap:
            score += 100
            break
    if "FTDI" in manuf or "FTDI" in prod or "FTDI" in desc:
        score += 20
    if "FT232" in prod or "FT232" in desc:
        score += 15
    if dev.startswith("/dev/ttyusb"):
        score += 5
    if "USB" in desc:
        score += 2
    return score

def detect_fluke_device() -> Dict[str, Optional[str]]:
    print("Probing for Fluke BT500-series (FTDI). Connect it now.\n")
    ignored: set[str] = set()

    def get_candidates():
        allp = [port_signature(p) for p in list_ports.comports()]
        cands = [sig for sig in allp if is_usb_serial(sig)]
        cands.sort(key=rank_port, reverse=True)
        return cands

    candidates = get_candidates()
    if candidates:
        print("Found USB serial device(s) attached at startup.\n")
        for sig in candidates:
            k = device_key(sig)
            if k in ignored:
                continue
            pretty_print_port(sig)
            ans = input("\nIs this your Fluke BT5xx meter? [Y/n]: ").strip().lower()
            if ans in ("", "y", "yes"):
                return sig
            ignored.add(k)
            print("Okay, ignoring this device. Still listening...\n")
    else:
        print("Waiting for a USB serial device to appear...\n")

    seen = [port_signature(p) for p in list_ports.comports()]
    try:
        while True:
            now_list = [port_signature(p) for p in list_ports.comports()]
            new_or_changed: List[Dict[str, Optional[str]]] = []
            for sig in now_list:
                if not is_usb_serial(sig):
                    continue
                if not any(sig.get("device") == s.get("device") and sig.get("hwid") == s.get("hwid") for s in seen):
                    new_or_changed.append(sig)

            if not new_or_changed:
                for sig in now_list:
                    if not is_usb_serial(sig):
                        continue
                    for s in seen:
                        if sig.get("device") == s.get("device") and sig.get("hwid") != s.get("hwid"):
                            new_or_changed.append(sig)
                            break

            if new_or_changed:
                new_or_changed.sort(key=rank_port, reverse=True)
                for sig in new_or_changed:
                    k = device_key(sig)
                    if k in ignored:
                        continue
                    pretty_print_port(sig)
                    ans = input("\nIs this your Fluke BT5xx meter? [Y/n]: ").strip().lower()
                    if ans in ("", "y", "yes"):
                        return sig
                    ignored.add(k)
                    print("Okay, ignoring this device. Still listening...\n")

            seen = now_list
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nInterrupted by user.")
        sys.exit(1)

# ===================
# Serial I/O helpers
# ===================

def open_serial(port: str) -> serial.Serial:
    return serial.Serial(
        port=port, baudrate=BAUDRATE, bytesize=8, parity="N", stopbits=1,
        timeout=READ_TIMEOUT, write_timeout=WRITE_TIMEOUT
    )

def _clean_line(s: bytes) -> str:
    try: t = s.decode("utf-8", "ignore")
    except: t = s.decode("latin-1", "ignore")
    t = t.replace("\r", "").rstrip("\n")
    return t

def send(ser: serial.Serial, s: str):
    if not s.endswith("\r\n"):
        s = s + "\r\n"
    ser.write(s.encode("ascii", "ignore"))
    ser.flush()

def read_response_lines(ser: serial.Serial, since_cmd: str) -> list[str]:
    lines: list[str] = []
    start = time.time()
    gaps = 0
    while True:
        b = ser.readline()
        if not b:
            gaps += 1
            if (time.time() - start) > CMD_TIMEOUT or gaps >= 2:
                break
            continue
        gaps = 0
        t = _clean_line(b)
        if not t:
            continue
        if t.strip() == since_cmd.strip():
            continue
        if t.strip() in ("!>", "=>"):
            continue
        lines.append(t)
    return [ln for ln in lines if ln.strip()]

def simple_query(ser: serial.Serial, cmd: str) -> list[str]:
    send(ser, cmd)
    return read_response_lines(ser, cmd)

def payload_only(lines: list[str]) -> list[str]:
    out = []
    for ln in lines:
        s = ln.strip()
        if re.match(r"^[0-9A-Fa-f]{2}[A-Za-z0-9+/=]+[0-9A-Fa-f]{2}$", s):
            out.append(s)
    return out

def payload_char_count(lines: list[str]) -> int:
    n = 0
    for s in lines:
        n += max(len(s.strip()) - 4, 0)
    return n

def decoded_len_from_payload(lines: list[str]) -> int:
    payload = "".join(s[2:-2] for s in lines if len(s.strip()) > 4)
    if not payload:
        return 0
    try:
        return len(base64.b64decode(payload, validate=True))
    except Exception:
        pad = "=" * ((4 - (len(payload) % 4)) % 4)
        try:
            return len(base64.b64decode(payload + pad))
        except Exception:
            eq = payload.count("=")
            return (len(payload) // 4) * 3 - min(eq, 2)

def safe_teardown(ser):
    print("\nclosing connection…")
    if not ser:
        return
    with suppress(Exception):
        ser.write(b"local\r\n"); ser.flush()
        ser.readline(); ser.readline()
        print("  [✓] REMOTE closed")
    with suppress(Exception):
        ser.write(b"disconnect\r\n"); ser.flush()
        ser.readline(); ser.readline()
        print("  [✓] Meter disconnected")
    with suppress(Exception):
        ser.close()

# ================
# REMOTE gate
# ================

def wait_for_meter_remote(ser: serial.Serial) -> bool:
    print("  [i] Connecting to meter. Ensure the meter is powered ON")
    print("  [i] waiting for REMOTE access…")
    print("\n  (CTRL+C to exit)\n")    

    start = time.time()
    while True:
        _ = simple_query(ser, "remote")
        resp = simple_query(ser, "listdmm")
        joined = "\n".join(resp).lower()
        if "commands only available in remote mode" not in joined and resp:
            print("  [✓] Meter response detected")
            print("  [✓] REMOTE access confirmed")
            print("  [✓] Connection ready")
            return True
        if (time.time() - start) > REMOTE_WAIT_MAX:
            print("  [x] Timed out waiting for REMOTE")
            return False
        time.sleep(1.0)

# =========================
# Meter ID (*IDN?) parsing
# =========================

def _safe_token(s: Optional[str]) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", (s or "").strip()).strip("_").lower() or "unnamed"

def fetch_meter_info(ser: serial.Serial, data_obj: dict):
    lines = simple_query(ser, "*IDN?")
    brand = model = serial_no = None
    disp_fw = ana_fw = None
    if lines:
        if len(lines) >= 1:
            m = re.match(r"^\s*([A-Za-z]+)\s+([A-Za-z0-9\-]+)\s*,\s*([0-9.]+)\s*,\s*([A-Za-z0-9]+)", lines[0])
            if m:
                brand, model, disp_fw, serial_no = m.group(1), m.group(2), m.group(3), m.group(4)
        if len(lines) >= 2:
            m2 = re.match(r"^\s*AP\s*,\s*([0-9.]+)", lines[1])
            if m2:
                ana_fw = m2.group(1)

    brand = brand or "FLUKE"
    model = model or "BT500_Series"

    data_obj["meter"] = {
        "brand": brand,
        "model": model,
        "serial": serial_no or "",
        "firmware": {
            "display_board": float(disp_fw) if disp_fw else "",
            "analog_board": float(ana_fw) if ana_fw else "",
        }
    }

    print(f"\nMeter information")
    print(f"  [✓] {brand} {model}")
    print(f"  [✓] Serial #: {serial_no or 'n/a'}")
    if disp_fw or ana_fw:
        print(f"  [✓] Firmware:")
        print(f"       - Display: {disp_fw or 'n/a'}")
        print(f"       - Analog: {ana_fw or 'n/a'}")

# =================
# Get Profiles
# =================

def parse_profile_list(lines: list[str]) -> OrderedDict:
    profiles = OrderedDict()
    for ln in lines:
        m = PROFILE_LIST_RE.match(ln)
        if not m:
            continue
        d = m.groupdict()
        idx = int(d["idx"])
        profiles[idx] = {
            "name": d["name"],
            "created": d["created"],
            "edited": d["edited"],
            "expected_bytes": int(d["size"]),
        }
    return profiles

def get_profiles(ser: serial.Serial, data_obj: dict):
    print("\nsearching for profiles …")
    lp = simple_query(ser, "listprofile -l -e")
    profiles = parse_profile_list(lp)

    print(f"{len(profiles)} profiles found")
    for idx, meta in profiles.items():
        print(f'  [✓][{meta["edited"]}] {meta["name"]}')

    print("\ndownloading sequence recordings …")
    for idx, meta in profiles.items():
        resp = simple_query(ser, f"getprofile {idx}")
        payload = payload_only(resp)
        recv_bytes = decoded_len_from_payload(payload)
        exp = meta["expected_bytes"]
        print(f'  [<] {meta["name"]}: received {recv_bytes} / {exp} bytes')
        meta["lines"] = payload
        data_obj["profiles"] = profiles

# ==========
# Get DMM
# ==========

def parse_listdmm_counts(lines: list[str]) -> dict:
    out = {}
    for ln in lines:
        s = ln.strip().lower()
        if not s or s.startswith("*error"):
            continue
        m = re.match(r"^(battery|vdc|vac|ripple)\s+(\d+)\s*$", s)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out

def get_dmms(ser: serial.Serial, data_obj: dict):
    print("\nsearching for dmm meter readings …")
    dmm_list = simple_query(ser, "listdmm")
    counts = parse_listdmm_counts(dmm_list)

    print("meter readings found")
    for key in DMM_KEYS_ORDER:
        if key in counts:
            print(f"  [✓] {key.capitalize()} - {counts[key]}")

    print("\ndownloading readings …")
    dmm_data = {}
    for key in DMM_KEYS_ORDER:
        c = counts.get(key, 0)
        if c <= 0:
            continue
        resp = simple_query(ser, f"getdmm {key}")
        if any(ln.strip().lower().startswith("*error") for ln in resp):
            continue
        payload = payload_only(resp)
        recv_bytes = decoded_len_from_payload(payload)
        print(f"  [<] {key.capitalize()}: received {recv_bytes} bytes")
        dmm_data[key] = {"count": c, "lines": payload}

    if dmm_data:
        data_obj["dmm"] = dmm_data

# ===============
# Get Threshold
# ===============

def get_threshold(ser: serial.Serial, data_obj: dict):
    print("\nsearching for thresholds …")
    resp = simple_query(ser, "getthreshold")
    if any(ln.strip().lower().startswith("*error") for ln in resp):
        return
    payload = payload_only(resp)
    if payload:
        print("thresholds found")
        recv_chars = payload_char_count(payload)
        print(f"  [<] Threshold: received {recv_chars} bytes")
        data_obj["threshold"] = {"lines": payload}

# =============
# get all
# =============

def get_all(ser: serial.Serial) -> dict:
    data = {}
    fetch_meter_info(ser, data)
    get_profiles(ser, data)
    get_dmms(ser, data)
    get_threshold(ser, data)
    return data

# =======================================
# Profiles CSV tooling 
# =======================================

def u8(b, o):       return b[o]
def u16u_le(b, o):  return int.from_bytes(b[o:o+2], "little", signed=False)
def u32_le(b, o):   return int.from_bytes(b[o:o+4], "little", signed=False)

def decode_str_bytes(bs: bytes) -> str:
    return bs.decode("latin-1", errors="ignore").split("\x00", 1)[0].strip()

def ts_iso(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def format_by_offset(value_raw: int, offset: int) -> str:
    if offset == 0: return str(value_raw)
    if offset == 1: return f"{value_raw/10:.1f}"
    if offset == 2: return f"{value_raw/100:.2f}"
    if offset == 3: return f"{value_raw/1000:.3f}"
    try:
        val = value_raw / (10 ** offset)
        return f"{val:.6f}".rstrip("0").rstrip(".")
    except Exception:
        return str(value_raw)

UNIT_MAP = {
    0:"None", 1:"Millohm", 2:"Volt", 3:"Amp", 4:"Hz", 5:"Hz_DC", 6:"Degree_C", 7:"Degree_F", 8:"Num"
}

def calc_reading(raw4: bytes) -> Dict:
    vr  = int.from_bytes(raw4[0:2], "little", signed=True)
    off = raw4[2]
    uc  = raw4[3]
    disp = format_by_offset(vr, off)
    try: val = vr / (10 ** off)
    except Exception: val = None
    return {"value_raw": vr, "offset": off, "unit_code": uc,
            "unit": UNIT_MAP.get(uc, f"U{uc}"), "value": val, "display": disp}

def rebuild_b64_from_lines(lines: List[str]) -> str:
    out = []
    for s in (ln.strip() for ln in lines):
        if not s: continue
        if len(s) > 4:
            out.append(s[2:-2])
    return "".join(out)

def verify_header_checksum(blob: bytes):
    if len(blob) < 148:
        return ("short", None, None)
    calc   = (sum(blob[0:140]) & 0xFFFFFFFF)
    stored = u32_le(blob, 144)
    if stored == 0:
        return ("unset", calc, stored)
    return ("valid" if stored == calc else "mismatch", calc, stored)

def sanity_check_header(h: Dict) -> tuple[bool,str]:
    # Accept either rendering of the 0xF521 magic
    if h["magic"] not in ("f521", "21f5"):
        return False, f"Bad magic: {h['magic']}"
    if not (1 <= h["battery_num"] <= 1000):
        return False, f"Unreasonable battery_num: {h['battery_num']}"
    try:
        dtc = datetime.datetime.fromisoformat(h["time_create"])
        dte = datetime.datetime.fromisoformat(h["time_edit"])
    except Exception as e:
        return False, f"Bad timestamps: {e}"
    if dte.year < 2000 or dte.year > datetime.datetime.now().year + 10:
        return False, f"Suspicious edit date: {h['time_edit']}"
    return True, "ok"

def safe_name(s: str) -> str:
    return "".join(c if c.isalnum() or c in "._- " else "_" for c in s).strip().replace("  ", " ")

def parse_profile_blob(blob: bytes) -> Dict:
    p = 0
    def take(n): nonlocal p; r=blob[p:p+n]; p+=n; return r

    magic     = take(2)
    version   = take(2)
    signature = take(64)
    t_create  = u32_le(blob, p); p+=4
    t_edit    = u32_le(blob, p); p+=4
    site_name    = decode_str_bytes(take(16))
    device_name  = decode_str_bytes(take(16))
    batt_type    = decode_str_bytes(take(16))
    device_id    = u8(blob, p); p+=1
    batt_series  = u8(blob, p); p+=1
    batt_num     = u16u_le(blob, p); p+=2
    batt_start   = u16u_le(blob, p); p+=2
    vdc_num      = u8(blob, p); p+=1
    vac_num      = u8(blob, p); p+=1
    ripple_num   = u8(blob, p); p+=1
    aux_byte     = u8(blob, p); p+=1
    aux_num      = ripple_num

    capacity     = u16u_le(blob, p); p+=2
    finished_batt= u16u_le(blob, p); p+=2
    finished_seg = u8(blob, p);      p+=1
    _reserved5   = take(5)
    checksum4    = take(4)

    header = {
        "magic": magic.hex(),
        "version": version.hex(),
        "signature": decode_str_bytes(signature),
        "time_create": ts_iso(t_create),
        "time_edit":   ts_iso(t_edit),
        "site_name": site_name,
        "device_name": device_name,
        "battery_type": batt_type,
        "device_id": device_id,
        "battery_series": batt_series,
        "battery_num": batt_num,
        "battery_start_id": batt_start,
        "vdc_num": vdc_num,
        "vac_num": vac_num,
        "ripple_num": ripple_num,
        "aux_num": aux_num,
        "capacity_Ah": capacity,
        "finished_battery_number": finished_batt,
        "finished_segment": finished_seg,
        "checksum_hex": checksum4.hex()
    }

    segments = []
    while p < len(blob):
        if p + 8 > len(blob):
            break
        seg_type = u8(blob, p); p+=1
        p+=1
        count    = u16u_le(blob, p); p+=2
        read_len = u8(blob, p); p+=1
        channels = u8(blob, p); p+=1
        p+=2

        vals = []
        for _ in range(count):
            ts = u32_le(blob, p); p+=4
            if ts == 0:
                p+=4
                if read_len >= 12:
                    p+=4
                    if read_len >= 16:
                        p+=4
                vals.append({"time":0,"main":None,"second":None,"third":None})
                continue

            main = calc_reading(blob[p:p+4]); p+=4
            second = third = None
            if read_len >= 12:
                second = calc_reading(blob[p:p+4]); p+=4
                if read_len >= 16:
                    third = calc_reading(blob[p:p+4]); p+=4

            if channels == 1:
                second=None; third=None
            elif channels == 2:
                third=None

            vals.append({"time":ts, "main":main, "second":second, "third":third})

        segments.append({"type":seg_type, "count":count, "read_len":read_len,
                         "channels":channels, "values":vals})

    return {"header": header, "segments": segments}

def classify_segments(all_segments):
    buckets = { 'T1':[], 'T2':[], 'T3':[], 'T4':[], 'T5':[], 'T6':[], 'T7':[] }
    for seg in all_segments:
        st = seg.get("type", None)
        ch = seg.get("channels", 0)
        if st in (0,1,2,3,4,5,6):
            idx = {0:'T1',1:'T2',2:'T3',3:'T4',4:'T5',5:'T6',6:'T7'}[st]
            buckets[idx].append(seg)
            continue

        def first_units(seg):
            for v in seg["values"]:
                m = v["main"]; s = v["second"]; t = v["third"]
                mu = m["unit_code"] if m else None
                su = s["unit_code"] if s else None
                tu = t["unit_code"] if t else None
                return mu, su, tu
            return None, None, None

        mu, su, tu = first_units(seg)
        if ch == 3 and mu == 1 and su == 2:
            buckets['T1'].append(seg)
        elif ch == 2 and mu == 2 and su == 4:
            buckets['T3'].append(seg)
        elif ch == 2 and mu == 2 and su == 2:
            buckets['T4'].append(seg)
        elif ch == 2 and mu == 3 and (su in (4,5)):
            buckets['T5'].append(seg)
        elif ch == 1 and mu == 2:
            buckets['T2'].append(seg)
        elif ch == 1 and mu == 1:
            buckets['T7'].append(seg)
        else:
            if ch == 1:
                buckets['T2'].append(seg)
    return buckets

def write_identical_csv(raw_block_lines: List[str], parsed: Dict, out_path: str) -> str:
    """
    Updated to write directly to a provided full out_path (no extra subfolders).
    """
    h = parsed["header"]
    buckets = classify_segments(parsed["segments"])

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)

        w.writerow(["Internal ProfileID", str(uuid.uuid4())])
        w.writerow(["Location", h["site_name"]])
        w.writerow(["Device Name", h["device_name"]])
        w.writerow(["Device ID", h["device_id"]])
        w.writerow(["Battery Series", h["battery_series"]])
        w.writerow(["Battery Type", h["battery_type"]])
        w.writerow(["Battery Number", h["battery_num"]])
        w.writerow(["Battery Start ID", h["battery_start_id"]])
        w.writerow(["Capacity", f'{h["capacity_Ah"]} Ah'])
        w.writerow(["Time Created", h["time_create"]])
        w.writerow(["Time Modified", h["time_edit"]])
        for i in range(1,6):
            w.writerow([f"Custom Value {i}", ""])

        # T1
        w.writerow(["Table1","mΩ-Volt (Temperature)"]); w.writerow(["--------------------"])
        w.writerow(["ID","Resistance(mΩ)","VDC","Temperature(℃)","Time"])
        for seg in buckets['T1']:
            for idx, v in enumerate(seg["values"], start=1):
                if v["time"] == 0: continue
                rid = f"{idx:03d}"
                R = v["main"]["display"]   if v["main"]   else ""
                V = v["second"]["display"] if v["second"] else ""
                T = v["third"]["display"]  if v["third"]  else ""
                w.writerow([rid, R, V, T, ts_iso(v["time"])])

        # T2
        w.writerow(["Table2","VDC"]); w.writerow(["--------------------"])
        w.writerow(["ID","VDC","Time"])
        for seg in buckets['T2']:
            for idx, v in enumerate(seg["values"], start=1):
                if v["time"] == 0: continue
                rid = f"{idx:03d}"
                V = v["main"]["display"] if v["main"] else ""
                w.writerow([rid, V, ts_iso(v["time"])])

        # T3
        w.writerow(["Table3","VAC"]); w.writerow(["--------------------"])
        w.writerow(["ID","VAC","HZ","Time"])
        for seg in buckets['T3']:
            for idx, v in enumerate(seg["values"], start=1):
                if v["time"] == 0: continue
                rid = f"{idx:03d}"
                VAC = v["main"]["display"]   if v["main"]   else ""
                HZ  = v["second"]["display"] if v["second"] else ""
                w.writerow([rid, VAC, HZ, ts_iso(v["time"])])

        # T4
        w.writerow(["Table4","RIPPLE"]); w.writerow(["--------------------"])
        w.writerow(["ID","mVAC","VDC","Time"])
        for seg in buckets['T4']:
            for idx, v in enumerate(seg["values"], start=1):
                if v["time"] == 0: continue
                rid = f"{idx:03d}"
                mVAC = v["main"]["display"]   if v["main"]   else ""
                VDC  = v["second"]["display"] if v["second"] else ""
                w.writerow([rid, mVAC, VDC, ts_iso(v["time"])])

        # T5
        w.writerow(["Table5","AUX"]); w.writerow(["--------------------"])
        w.writerow(["ID","AAC/ADC","HZ/DC","Time"])
        for seg in buckets['T5']:
            for idx, v in enumerate(seg["values"], start=1):
                if v["time"] == 0: continue
                rid = f"{idx:03d}"
                A    = v["main"]["display"]   if v["main"]   else ""
                HZDC = v["second"]["display"] if v["second"] else ""
                w.writerow([rid, A, HZDC, ts_iso(v["time"])])

        # T6
        w.writerow(["Table6","DISCHARGE VOLTS"]); w.writerow(["--------------------"])
        if buckets['T6'] and any(v["time"] for s in buckets['T6'] for v in s["values"]):
            w.writerow(["ID","VDC","Time"])
            for seg in buckets['T6']:
                for idx, v in enumerate(seg["values"], start=1):
                    if v["time"] == 0: continue
                    rid = f"{idx:03d}"
                    V   = v["main"]["display"] if v["main"] else ""
                    w.writerow([rid, V, ts_iso(v["time"])])
        else:
            f.write('"ID",\r\n')

        # T7
        w.writerow(["Table7","Strap"]); w.writerow(["--------------------"])
        w.writerow(["ID","Resistance(mΩ)","Time"])
        for seg in buckets['T7']:
            for idx, v in enumerate(seg["values"], start=1):
                if v["time"] == 0: continue
                rid = f"{idx:03d}"
                R = v["main"]["display"] if v["main"] else ""
                w.writerow([rid, R, ts_iso(v["time"])])

        w.writerow(["--------------------"])
        w.writerow(["Below is for import data back Battery Manager, Please DO NOT remove or modify!"])
        w.writerow(["<-------------------->"])
        for s in raw_block_lines:
            s = s.strip()
            if s:
                f.write(s + "\r\n")

    return out_path

# =========================
# Profiles processing 
# =========================

def process_profiles(data: Dict) -> None:
    """
    Writes CSVs to captures/<brand>_<model>/<site>/<profile_name>_YYYY_MM_DD.csv
    """
    meter = data.get("meter") or {}
    brand = _safe_token(meter.get("brand") or "fluke")
    model = _safe_token(meter.get("model") or "bt500_series")
    root  = os.path.join(os.getcwd(), "captures", f"{brand}_{model}")
    os.makedirs(root, exist_ok=True)

    profiles = data.get("profiles", {})
    ordered_keys = sorted(profiles.keys(), key=lambda k: int(k) if str(k).isdigit() else k)

    print(f"\nprocessing profile sequences …")
    for key in ordered_keys:
        prof = profiles[key]
        name = prof.get("name", f"profile_{key}")
        lines = [ln for ln in prof.get("lines", []) if ln.strip()]

        joined = rebuild_b64_from_lines(lines)
        try:
            blob = base64.b64decode(joined, validate=True)
        except Exception:
            blob = base64.b64decode(joined + "==")

        status, calc, stored = verify_header_checksum(blob)
        if status == "mismatch":
            print(f"[x] {name}: Header checksum mismatch (calc=0x{calc:08X} stored=0x{stored:08X})")
            continue
        elif status == "short":
            print(f"[x] {name}: Blob too short for checksum")
            continue

        parsed = parse_profile_blob(blob)
        ok, msg = sanity_check_header(parsed["header"])
        if not ok:
            print(f"[x] {name}: Sanity check failed: {msg}")
            continue

        # Out path
        site = parsed["header"].get("site_name") or "unknown_site"
        edt = parsed["header"]["time_edit"].split(" ", 1)[0]  # YYYY-MM-DD
        y, m, d = edt.split("-")
        date_str = f"{y}_{m}_{d}"
        out_dir = os.path.join(root, re.sub(r"[^A-Za-z0-9._-]+", "_", site.strip()).strip("_"))
        os.makedirs(out_dir, exist_ok=True)
        out_name = f'{name}_{date_str}.csv'
        out_path = os.path.join(out_dir, out_name)

        write_identical_csv(lines, parsed, out_path=out_path)
        print(f"  [✓] {out_name}")


# =========================
# DMM CSV 
# =========================

def safe_name_keep_case(s: str | None) -> str:
    t = (s or "").strip()
    return "".join(c if c.isalnum() or c in "._- " else "_" for c in t).strip() or "unnamed"

def ts_iso_utc(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def _decode_blob_from_lines(b64_lines: List[str]) -> bytes:
    if not b64_lines:
        return b""
    joined = rebuild_b64_from_lines(b64_lines)
    try:
        return base64.b64decode(joined, validate=True)
    except Exception:
        pad = "=" * ((4 - (len(joined) % 4)) % 4)
        return base64.b64decode(joined + pad)

def _most_recent_dmm_ts(dmm: Dict) -> int | None:
    if not dmm:
        return None
    sizes = {"battery": 16, "vdc": 8, "vac": 12, "ripple": 12}
    latest: int | None = None
    for key, rec_size in sizes.items():
        entry = dmm.get(key) or {}
        lines = payload_only(entry.get("lines") or [])
        blob = _decode_blob_from_lines(lines)
        if not blob:
            continue
        p = 0
        while p + rec_size <= len(blob):
            ts = int.from_bytes(blob[p:p+4], "little", signed=True)
            if latest is None or ts > latest:
                latest = ts
            p += rec_size
    return latest

def write_dmm_csv(out_path: str, data: Dict) -> None:
    meter = data.get("meter") or {}
    dmm   = data.get("dmm")   or {}

    brand = safe_name_keep_case(meter.get("brand") or "FLUKE")
    model = safe_name_keep_case(meter.get("model") or "BT500_Series")
    serial = meter.get("serial") or ""
    fw = meter.get("firmware") or {}
    disp_fw = fw.get("display_board", "")
    ana_fw  = fw.get("analog_board", "")

    types_order = ["battery", "vdc", "vac", "ripple"]

    counts: dict[str, int] = {}
    lines_map: dict[str, List[str]] = {}
    for key in types_order:
        entry = dmm.get(key) or {}
        counts[key] = int(entry.get("count") or 0)
        lines_map[key] = payload_only(entry.get("lines") or [])

    decoded_rows = {
        "battery": [],
        "vdc":     [],
        "vac":     [],
        "ripple":  [],
    }

    # Battery
    blob = _decode_blob_from_lines(lines_map["battery"])
    p = 0; rid = 1
    while p + 16 <= len(blob):
        ts = int.from_bytes(blob[p:p+4], "little", signed=True); p += 4
        main   = calc_reading(blob[p:p+4]); p += 4
        second = calc_reading(blob[p:p+4]); p += 4
        third  = calc_reading(blob[p:p+4]); p += 4
        decoded_rows["battery"].append([f"{rid:03d}", main["display"], second["display"], third["display"], ts_iso_utc(ts)])
        rid += 1

    # VDC
    blob = _decode_blob_from_lines(lines_map["vdc"])
    p = 0; rid = 1
    while p + 8 <= len(blob):
        ts = int.from_bytes(blob[p:p+4], "little", signed=True); p += 4
        main = calc_reading(blob[p:p+4]); p += 4
        decoded_rows["vdc"].append([f"{rid:03d}", main["display"], ts_iso_utc(ts)])
        rid += 1

    # VAC
    blob = _decode_blob_from_lines(lines_map["vac"])
    p = 0; rid = 1
    while p + 12 <= len(blob):
        ts = int.from_bytes(blob[p:p+4], "little", signed=True); p += 4
        main   = calc_reading(blob[p:p+4]); p += 4
        second = calc_reading(blob[p:p+4]); p += 4
        decoded_rows["vac"].append([f"{rid:03d}", main["display"], second["display"], ts_iso_utc(ts)])
        rid += 1

    # Ripple
    blob = _decode_blob_from_lines(lines_map["ripple"])
    p = 0; rid = 1
    while p + 12 <= len(blob):
        ts = int.from_bytes(blob[p:p+4], "little", signed=True); p += 4
        main   = calc_reading(blob[p:p+4]); p += 4
        second = calc_reading(blob[p:p+4]); p += 4
        decoded_rows["ripple"].append([f"{rid:03d}", main["display"], second["display"], ts_iso_utc(ts)])
        rid += 1

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)

        w.writerow(["Internal DMM ExportID", str(uuid.uuid4())])
        w.writerow(["Meter Brand", brand])
        w.writerow(["Meter Model", model])
        w.writerow(["Meter Serial", serial])
        w.writerow(["Display FW", disp_fw])
        w.writerow(["Analog FW",  ana_fw])

        w.writerow(["Battery", len(decoded_rows["battery"]) or counts["battery"]])
        w.writerow(["VDC",     len(decoded_rows["vdc"])     or counts["vdc"]])
        w.writerow(["VAC",     len(decoded_rows["vac"])     or counts["vac"]])
        w.writerow(["Ripple",  len(decoded_rows["ripple"])  or counts["ripple"]])

        w.writerow([])
        w.writerow(["table1", "Battery"])
        w.writerow(["--------------------"])
        w.writerow(["ID","Resistance(mΩ)","VDC","Temperature(℃)","Time"])
        for row in decoded_rows["battery"]:
            w.writerow(row)

        w.writerow([])
        w.writerow(["table2", "VDC"])
        w.writerow(["--------------------"])
        w.writerow(["ID","VDC","Time"])
        for row in decoded_rows["vdc"]:
            w.writerow(row)

        w.writerow([])
        w.writerow(["table3", "VAC"])
        w.writerow(["--------------------"])
        w.writerow(["ID","VAC","HZ","Time"])
        for row in decoded_rows["vac"]:
            w.writerow(row)

        w.writerow([])
        w.writerow(["table4", "Ripple"])
        w.writerow(["--------------------"])
        w.writerow(["ID","mVAC","VDC","Time"])
        for row in decoded_rows["ripple"]:
            w.writerow(row)

        w.writerow([])
        w.writerow(["--------------------"])
        w.writerow(["Please DO NOT remove or modify data below this line"])
        w.writerow(["<-------------------->"])
        for key in ["battery","vdc","vac","ripple"]:
            for s in lines_map[key]:
                f.write(s + "\r\n")

def process_dmm(data: Dict) -> None:
    meter = data.get("meter") or {}
    dmm   = data.get("dmm")   or {}

    brand = _safe_token(meter.get("brand") or "fluke")
    model = _safe_token(meter.get("model") or "bt500_series")

    root = os.path.join(os.getcwd(), "captures", f"{brand}_{model}", "dmm_readings")
    os.makedirs(root, exist_ok=True)

    print("\nprocessing meter readings...")

    ts_latest = _most_recent_dmm_ts(dmm)
    if ts_latest is not None:
        dt = datetime.datetime.fromtimestamp(ts_latest, datetime.timezone.utc)
    else:
        dt = datetime.datetime.now(datetime.timezone.utc)
    date_str = f"{dt.year:04d}_{dt.month:02d}_{dt.day:02d}"

    file_name = f"{brand}_{model}_dmm_readings_{date_str}.csv"
    out_path = os.path.join(root, file_name)

    write_dmm_csv(out_path, data)
    print(f"  [✓] {brand}_{model}_dmm_readings_{date_str}.csv")

# =========================
# Thresholds CSV
# =========================

def _b64_to_bytes(lines: List[str]) -> bytes:
    if not lines:
        return b""
    joined = rebuild_b64_from_lines(lines)
    try:
        return base64.b64decode(joined, validate=True)
    except Exception:
        pad = "=" * ((4 - (len(joined) % 4)) % 4)
        return base64.b64decode(joined + pad)

def _parse_thresholds_blob(blob: bytes) -> List[dict]:
    recs = []
    p = 0
    while p + 32 <= len(blob):
        rec = blob[p:p+32]; p += 32
        valid          = rec[0]
        imp_warn       = rec[1]
        imp_fail       = rec[2]
        use_imp_lower  = rec[3]
        # Correct float decoding (little-endian IEEE754)
        imp_ref        = round(struct_unpack_f(rec[4:8]),   2)
        imp_lower      = round(struct_unpack_f(rec[8:12]),  2)
        volt_lower     = round(struct_unpack_f(rec[12:16]), 2)
        # Notes = 16 bytes, ASCII, NUL-padded — cut at first NUL, strip spaces
        notes_raw      = rec[16:32]
        notes          = notes_raw.decode("ascii", errors="ignore").split("\x00", 1)[0].strip()

        recs.append({
            "Valid": valid,
            "ImpWarning": imp_warn,
            "ImpFail": imp_fail,
            "UseImpLower": use_imp_lower,
            "ImpRef": imp_ref,
            "ImpLower": imp_lower,
            "VoltLower": volt_lower,
            "Notes": notes
        })
    return recs


def struct_unpack_f(b4: bytes) -> float:
    # IEEE754 float32 little-endian
    import struct
    return struct.unpack("<f", b4)[0]

def write_thresholds_csv(out_path: str, data: Dict) -> None:
    meter = data.get("meter") or {}
    brand = safe_name_keep_case(meter.get("brand") or "FLUKE")
    model = safe_name_keep_case(meter.get("model") or "BT500_Series")
    serial = meter.get("serial") or ""
    fw = meter.get("firmware") or {}
    disp_fw = fw.get("display_board", "")
    ana_fw  = fw.get("analog_board", "")

    th = (data.get("threshold") or {}).get("lines") or []
    th_lines = payload_only(th)
    blob = _b64_to_bytes(th_lines)
    records = _parse_thresholds_blob(blob)

    # keep only non-zero thresholds in the display/count
    def is_non_zero(rec: dict) -> bool:
        return any([
            rec["Valid"] != 0,
            rec["ImpWarning"] != 0,
            rec["ImpFail"] != 0,
            rec["UseImpLower"] != 0,
            abs(rec["ImpRef"]) > 1e-9,
            abs(rec["ImpLower"]) > 1e-9,
            abs(rec["VoltLower"]) > 1e-9,
            (rec["Notes"] or "").strip() != ""
        ])

    filtered = [r for r in records if is_non_zero(r)]
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    with open(out_path, "w", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)

        # Header meta (like DMM)
        w.writerow(["Internal Threshold ExportID", str(uuid.uuid4())])
        w.writerow(["Meter Brand", brand])
        w.writerow(["Meter Model", model])
        w.writerow(["Meter Serial", serial])
        w.writerow(["Display FW", disp_fw])
        w.writerow(["Analog FW",  ana_fw])

        # Count displayed (non-zero) thresholds
        w.writerow(["Thresholds", len(filtered)])

        # Table header 
        w.writerow([])
        w.writerow(["table1", "Thresholds"])
        w.writerow(["--------------------"])
        w.writerow([
            "ID",
            "Valid",
            "Battery Resistance Warning (%)",
            "Battery Resistance Fail (%)",
            "Use Battery Resistance Low Limit",
            "Battery Resistance Reference (mΩ)",
            "Battery Resistance Low Limit (mΩ)",
            "Voltage Fail (V)",
            "Notes"
        ])

        # Emit only the non-zero ones (but keep original order/ID)
        rows_to_write = []
        for idx, rec in enumerate(records, start=1):
            if not is_non_zero(rec):
                continue
            rows_to_write.append([
                f"{len(rows_to_write)+1:02d}",
                str(rec["Valid"]),
                str(rec["ImpWarning"]),
                str(rec["ImpFail"]),
                str(rec["UseImpLower"]),
                f"{rec['ImpRef']:.2f}",
                f"{rec['ImpLower']:.2f}",
                f"{rec['VoltLower']:.2f}",
                rec["Notes"],
            ])

        for row in rows_to_write:
            w.writerow(row)

        # Raw block
        w.writerow([])
        w.writerow(["--------------------"])
        w.writerow(["Please DO NOT remove or modify data below this line"])
        w.writerow(["<-------------------->"])
        for s in th_lines:
            f.write(s + "\r\n")

def process_thresholds(data: Dict) -> None:
    meter = data.get("meter") or {}
    brand = _safe_token(meter.get("brand") or "fluke")
    model = _safe_token(meter.get("model") or "bt500_series")

    root = os.path.join(os.getcwd(), "captures", f"{brand}_{model}")
    os.makedirs(root, exist_ok=True)

    print("\nprocessing thresholds...")
    out_path = os.path.join(root, f"{brand}_{model}_thresholds.csv")
    write_thresholds_csv(out_path, data)
    print(f"  [✓] {brand}_{model}_thresholds.csv")

# =========================
# Session runner / main
# =========================

def run_session(dev_path: str) -> int:
    ser = None
    data = None
    success = False
    exit_code = 1  # default to generic failure

    try:
        ser = open_serial(dev_path)
        try:
            if not wait_for_meter_remote(ser):
                print("[x] Meter did not enter REMOTE in time.")
                exit_code = 2
                return exit_code

            # get & write outputs
            data = get_all(ser)
            process_profiles(data)
            process_dmm(data)
            process_thresholds(data)

            success = True
            exit_code = 0
            return 0

        finally:
            # Always close the session
            safe_teardown(ser)

    except serial.SerialException as e:
        print(f"[x] Serial error: {e}")
        exit_code = 1
        return exit_code

    except KeyboardInterrupt:
        print("\n[!] Interrupted by user.")
        exit_code = 130
        return exit_code

    finally:
        # Only show the success banner after teardown *and* only on success
        if success and data is not None:
            brand = (data.get("meter") or {}).get("brand", "fluke").lower()
            model = (data.get("meter") or {}).get("model", "bt500_series").lower()
            print("\nSuccess!")
            print("  [✓] Download has completed.")
            print(f"      Check the captures/{brand}_{model} directory")
            print("      for your downloaded files.")

def main():
    dev = detect_fluke_device()
    sel_line = f"{(dev.get('manufacturer') or '').strip()} {(dev.get('product') or '').strip()}".strip()
    print(f"\n{sel_line or (dev.get('device') or 'Serial device')} selected")

    dev_path = dev.get("device") or ""
    if not dev_path:
        print("[!] No device path found; aborting.")
        sys.exit(1)

    print(f"  [✓] Confirmed device node: {dev_path}")

    code = run_session(dev_path)
    sys.exit(code)

if __name__ == "__main__":
    main()
