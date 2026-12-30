"""ดึงข้อมูลน้ำล่าสุดจากกรมชลประทาน แล้วสร้าง dashboard.html ใหม่

ใช้:  python update.py
ต้องมี: Python 3.10+ (ตัวอ่าน PDF อยู่ในโฟลเดอร์ lib แล้ว)
"""
import base64
import datetime as D
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(HERE, "history.json")
STATE = os.path.join(HERE, "state.json")
PAGE = os.path.join(HERE, "dashboard.html")
TEMPLATE = os.path.join(HERE, "template.html")
LOG = os.path.join(HERE, "update.log")
HYD = "https://hyd-app-db.rid.go.th/webservice/"
DAM = "https://app.rid.go.th/reservoir/api/dam/public/"
REPORT = "https://water.rid.go.th/flood/flood/day"
TZ = D.timezone(D.timedelta(hours=7))
BIGDATA = "https://bigdata.rid.go.th/api/ma/dashboard/"
HYD_PAGE = "https://hyd-app-db.rid.go.th/hydro5hd_admsl.html"
# แผนลุ่มเจ้าพระยาในรายงานรวมน้ำที่ผันจากลุ่มแม่กลอง ต้องหักออกก่อนเทียบกับน้ำที่ 4 เขื่อนปล่อย
# ปีฤดูแล้ง (ปีที่เริ่ม พ.ย.): ล้าน ลบ.ม. ที่มา: รายงานผู้บริหารกรมชลประทาน 28 ธ.ค. 2569 หน้า 29 (4 เขื่อน 8,000 + แม่กลอง 1,000)
DIVERT = {2026: 1000}
REFETCH_DAYS = 3   # ดึงซ้ำย้อนหลัง เผื่อต้นทางแก้ตัวเลข
MAX_CATCHUP = 60   # ถ้าไม่ได้เปิดเครื่องนาน จะตามเก็บได้สูงสุดกี่วันต่อครั้ง


def log(msg):
    line = f"{D.datetime.now(TZ):%Y-%m-%d %H:%M:%S} {msg}"
    if sys.stdout:
        print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def get(url, data=None, headers=None, tries=3, timeout=45):
    err = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            err = e
            if getattr(e, "code", None) == 404:
                break
            time.sleep(2 * (attempt + 1))
    raise err


def num(v):
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def clean(vals, level):
    """ตัดค่าที่กระโดดผิดจากชั่วโมงข้างเคียง (พิมพ์ผิดที่ต้นทาง)"""
    out = list(vals)
    for h, x in enumerate(vals):
        if x is None:
            continue
        a = vals[h - 1] if h else None
        b = vals[h + 1] if h + 1 < len(vals) else None
        if a is not None and b is not None:
            t = 0.4 if level else max(80, 0.25 * a)
            if abs(x - a) > t and abs(x - b) > t and (x - a) * (x - b) > 0:
                out[h] = None
        if level:
            near = [y for y in vals[max(0, h - 6):h + 7] if y is not None]
            if abs(x - statistics.median(near)) > 0.9:
                out[h] = None
    return out


def fetch_station(day):
    th = f"{day:%d/%m/}{day.year + 543}"
    meta = json.loads(get(HYD + "HDService.svc/GetColModelAllHL5WLCriteriaMSL",
                          json.dumps({"hydro": {"UtokID": 5, "BasinID": 10, "TimeCurrent": th}}).encode(),
                          {"Content-Type": "application/json; charset=utf-8"}).decode("utf-8-sig"))
    codes = [x["titleText"].strip() for x in meta["groupHeadersStationCode"]]
    form = {"DW[UtokID]": 5, "DW[BasinID]": 10, "DW[TimeCurrent]": th, "_search": "false", "nd": 1,
            "rows": 100, "page": 1, "sidx": "indexhourly", "sord": "asc"}
    rows = json.loads(get(HYD + "getGroupHourlyWaterLevelReportAllHL5WLCriteriaMSL.ashx",
                          urllib.parse.urlencode(form).encode()).decode("utf-8-sig"))["rows"]
    if len(rows) != 24:
        raise ValueError(f"ได้ {len(rows)} ชั่วโมง ไม่ใช่ 24")
    col = lambda c: codes.index(c) + 1
    keys = {"p17": f"qvalues{col('P.17')}", "n67": f"qvalues{col('N.67')}", "c2": f"qvalues{col('C.2')}",
            "c13": f"qvalues{col('C.13')}", "up": f"wlvaluesabove{col('C.13')}"}
    rec, latest, hrs = {}, {}, []
    for name, key in keys.items():
        v = clean([num(r.get(key)) for r in rows], name == "up")
        good = [(h + 1, x) for h, x in enumerate(v) if x is not None]
        hrs.append(len(good))
        rec[name] = round(sum(x for _, x in good) / len(good), 3) if good else None
        rec[name + "_6"] = None if v[5] is None else round(v[5], 2)
        if good:
            latest[name] = {"v": round(good[-1][1], 2), "h": good[-1][0], "d": day.isoformat()}
    rec["hrs"] = min(hrs)
    return rec, latest


def fetch_dam(day):
    j = json.loads(get(DAM + day.isoformat()).decode("utf-8-sig"))
    if j["date"] != day.isoformat():
        raise ValueError("วันที่ไม่ตรง")
    dams = {d["id"]: d for g in j["data"] for d in g["dam"]}
    x = dams["200101"]
    if x["volume"] is None:
        raise ValueError("ยังไม่มีข้อมูล")
    # เขื่อนที่แสดงบนแผนที่: ภูมิพล สิริกิติ์ แควน้อย ป่าสัก
    big = {k: {"p": dams[i]["percent_storage"], "o": dams[i]["outflow"], "v": dams[i].get("volume"), "c": dams[i].get("storage")}
           for k, i in (("bb", "200101"), ("sk", "200102"), ("kn", "100107"), ("ps", "100301")) if i in dams}
    # น้ำใช้การและน้ำระบายรวม 4 เขื่อนหลัก (ภูมิพล สิริกิติ์ แควน้อย ป่าสัก) สำหรับส่วนหน้าแล้ง
    four = [dams.get(i) for i in ("200101", "200102", "100107", "100301")]
    rec = {"bo": x["outflow"], "so": dams.get("200102", {}).get("outflow"), "bp": x["percent_storage"], "bv": x["volume"]}
    if all(f and f["volume"] is not None for f in four):
        rec["u4"] = round(sum(f["volume"] - f["dead_storage"] for f in four), 1)
        rec["o4"] = round(sum(f["outflow"] or 0 for f in four), 2)
    return rec, big


def norm(t):
    t = re.sub("[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\ue000-\uf8ff\u0300-\u036f]", "", t).replace("\u0e33", "า")
    t = re.sub(r"(?<=[ก-ฮเ-ไา])[^\sก-๙()./,\-:+]{1,3}(?=[ก-ฮเ-ไา])", "", t)
    t = re.sub(r"(?<=[ผฒม])[^\sก-๙()]{1,3}(?=า)|(?<=อ)[:/.](?=ทอง)|(?<=แม)[:/.](?=นา)|(?<=ฝ)[^\sก-๙()]{1,3}(?=ง)", "", t)
    return re.sub(r"\s+", "", t)


N = r"(\d[\d,]*(?:\.\d+)?)"


def gate(s, p):
    m = re.search(p + r"[^\d]{0,25}?(?:" + N + r"ลบ|(ปด)|-ลบ)", s)
    return None if not m else num(m[1]) if m[1] else 0.0 if m[2] else None


def side(t, name, stop):
    m = re.search(r"ระบบสงนา(?:ทง)?ฝง" + name + r".{0,12}?รวม" + N + r"ลบ(.*)", t)
    if not m:
        raise ValueError("อ่านน้ำเข้าคลองในรายงานไม่ได้")
    return num(m[1]), re.split(stop, m[2][:520])[0]


def report_station(raw):
    """ค่าสถานีเวลา 06.00 น. จากรายงานประจำวัน ใช้แทนเมื่อเข้าเว็บไฮโดรไม่ได้"""
    t = re.sub("[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\ue000-\uf8ff\u0300-\u036f]", "", raw)
    t = re.sub(r"\s+", " ", t)
    pats = {"c2": r"C ?\. ?2 [^\d]{0,60}?([\d,]+(?:\.\d+)?) ?ลบ",
            "c13": r"C ?\. ?13 [^\d]{0,60}?([\d,]+(?:\.\d+)?) ?ลบ",
            "up": r"C ?\. ?13 .{0,200}?เหน.{0,4}อ ?เข.{0,4}อน ?\+? ?(1\d\.\d+)",
            "p17": r"P ?\. ?17 [^\d]{0,120}?\d\d\.\d+ [\d,]+ \d\d\.\d+ ([\d,]+(?:\.\d+)?) ",
            "n67": r"N ?\. ?67 [^\d]{0,120}?\d\d\.\d+ [\d,]+ \d\d\.\d+ ([\d,]+(?:\.\d+)?) "}
    out = {}
    for k, p in pats.items():
        m = re.search(p, t)
        out[k] = num(m[1]) if m else None
    return out


def report_tail(raw):
    """ระดับน้ำท้ายเขื่อนเจ้าพระยา 06.00 น. ม.(รทก.)"""
    t = re.sub(r"\s+", " ", re.sub("[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\ue000-\uf8ff\u0300-\u036f]", "", raw))
    m = re.search(r"C ?\. ?13 .{0,200}?เหน.{0,4}อ ?เข.{0,4}อน ?\+? ?1\d\.\d+.{0,80}?ทาย ?เข.{0,4}อน ?\+? ?(\d+\.\d+)", t)
    v = num(m[1]) if m else None
    return v if v and 4 < v < 18 else None


def report_salt(raw):
    """ความเค็ม กรัม/ลิตร: ปากคลองสำแล ท่าน้ำนนทบุรี ท่าน้ำสามเสน จุดที่รายงานลงขีดไว้เป็น None"""
    t = re.sub(r"\s+", " ", re.sub("[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\ue000-\uf8ff\u0300-\u036f]", "", raw))
    i = t.find("ความเคม (กร")
    if i < 0:
        return None
    # ตัวเลขเกณฑ์มีคำว่า "กรัมต่อลิตร" ต่อท้าย ส่วนเวลาอยู่ในวงเล็บ ค่าที่วัดได้ไม่มีทั้งสองอย่าง
    v = [float(x) for x in re.findall(r"(?<![\d.(])\d{1,2}\.\d\d(?![\d.])(?! ?(?:กร|น\.))", t[i:i + 520].split("ปากคลอง")[0])]
    first = re.match(r"[^)]*\) ?\d", t[i:]) is not None   # แถวแรก (สำแล) มีตัวเลขหรือเป็นขีด
    if len(v) == 1 and first:
        v = [v[0], None, None]
    elif len(v) == 2 and not first:
        v = [None, *v]
    return v if len(v) == 3 and all(x is None or 0 < x < 40 for x in v) else None


def report_map(raw):
    """ค่าสำหรับแผนที่: [วันนี้, เมื่อวาน, ความจุ] ของสถานีต้นน้ำ และน้ำผ่านเขื่อนพระรามหก"""
    t = re.sub(r"\s+", " ", re.sub("[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\ue000-\uf8ff\u0300-\u036f]", "", raw))
    st = {}
    for c in ("P.7A", "P.17", "N.5A", "N.67"):
        m = re.search(c.replace(".", r" ?\. ?") + r" [^\d]{0,120}?\d+\.\d+ ([\d,]+) (?:-?\d+\.\d+|-) ([\d,.]+|-) ([\d,.]+|-) ", t)
        if m:
            st[c] = [num(m[2]), num(m[3]), num(m[1])]
    m = re.search(r"พระรามหก ([\d,.]+) ?ลบ", t)
    return {"st": st, "r6": num(m[1]) if m else None}


def last_known(old, st, day):
    """ค่าล่าสุดที่รายงานเคยมีของแต่ละสถานี [ค่า, วันที่, ความจุ] ใช้บนแผนที่เมื่อรายงานวันนั้นลงขีดไว้ ไม่เข้าสูตร"""
    out = dict(old or {})
    for c, (now, before, cap) in st.items():
        for v, k in ((before, (day - D.timedelta(days=1)).isoformat()), (now, day.isoformat())):
            if v is not None and k >= out.get(c, [0, ""])[1]:
                out[c] = [v, k, cap]
    return out


def fetch_weather():
    """พยากรณ์ฝน (มม.) และอุณหภูมิรายวันจาก Open-Meteo ข้อมูลประกอบเท่านั้น"""
    spots = [("ชัยนาท", 15.19, 100.13), ("นครสวรรค์", 15.70, 100.13), ("ตาก (เขื่อนภูมิพล)", 17.24, 98.97)]
    url = ("https://api.open-meteo.com/v1/forecast?latitude=" + ",".join(str(x[1]) for x in spots)
           + "&longitude=" + ",".join(str(x[2]) for x in spots)
           + "&daily=precipitation_sum,temperature_2m_max,temperature_2m_min&timezone=Asia%2FBangkok&forecast_days=9")
    j = json.loads(get(url))
    if len(j) != len(spots):
        raise ValueError("จำนวนจังหวัดไม่ครบ")
    out = {"d": j[0]["daily"]["time"], "p": []}
    for (name, _, _), x in zip(spots, j):
        v = x["daily"]
        if v["time"] != out["d"]:
            raise ValueError("วันที่ของแต่ละจังหวัดไม่ตรงกัน")
        out["p"].append({"n": name, "r": v["precipitation_sum"], "hi": v["temperature_2m_max"], "lo": v["temperature_2m_min"]})
    return out


def big_data(kind):
    j = json.loads(get(BIGDATA + kind + "?basin=&province=&region=&rid=", tries=2, timeout=25))
    if not j.get("success") or not isinstance(j.get("data"), list):
        raise ValueError(f"{kind} ไม่มีข้อมูล")
    return j["data"]


def local_time(s):
    return D.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TZ)


def fetch_live(now, c2_6=None, up_6=None):
    """ค่าล่าสุดระหว่างวันจากเว็บ Big Data กรมชลประทาน แสดงประกอบเท่านั้น ไม่เข้าสูตรและไม่เก็บลงประวัติ"""
    out = {"st": {}, "s": []}
    lim = {"C.2": 6000, "C.13": 6000, "P.17": 4000, "N.67": 4000, "P.7A": 6000, "N.5A": 4000}

    def fresh(t):
        return t and now - D.timedelta(hours=36) < local_time(t) <= now + D.timedelta(minutes=10)
    piers = big_data("get_pier_all_agency")
    # ระดับเหนือเขื่อนระหว่างวัน: จุดวัดเหนือ ปตร.บรมธาตุ ห่างเขื่อน 3 กม. เทียบ 60 วัน ต่างจากเหนือเขื่อนราว 1 ซม. ในช่วงน้ำน้อย
    # ใช้ ปตร.พลเทพ ยืนยันเมื่อค่ากระโดดจาก 06.00 น. เกิน 1 ม.
    lev = {x.get("station_code"): x for x in piers
           if x.get("station_code") in ("T.BorommathatRegulator", "T.PholarhepRegulator")
           and num(x.get("wl_values_msl")) is not None and fresh(x.get("hourly_time_utc"))}
    x = lev.get("T.BorommathatRegulator")
    if x:
        v, w = num(x["wl_values_msl"]), num(lev.get("T.PholarhepRegulator", {}).get("wl_values_msl"))
        if 11 < v < 19 and (not up_6 or abs(v - up_6) <= 1 or (w is not None and abs(v - w) <= 0.3)):
            out["up"] = {"t": local_time(x["hourly_time_utc"]).isoformat(timespec="minutes")[:16], "v": round(v, 2)}
        else:
            log(f"live level {v} ผิดปกติ ไม่ใช้")
    for x in piers:
        c, v, t = x.get("station_code"), x.get("q_values"), x.get("hourly_time_utc")
        if c not in lim or not str(x.get("id")).startswith("RID_") or v is None or not fresh(t) or not 0 <= float(v) <= lim[c]:
            continue
        if c == "C.2" and c2_6 and not 0.4 < float(v) / c2_6 < 2.5:
            continue
        out["st"][c] = {"t": local_time(t).isoformat(timespec="minutes")[:16], "q": float(v), "l": x.get("wl_values_msl")}
    names = {"S1": "สำแล", "S001": "กรมชลประทาน สามเสน"}
    try:
        for x in big_data("get_water_quality"):
            v, t = x.get("salinity"), x.get("date_time")
            if x.get("code") in names and v is not None and fresh(t) and 0 < float(v) < 40:
                out["s"].append({"c": x["code"], "n": names[x["code"]], "t": local_time(t).isoformat(timespec="minutes")[:16], "v": float(v)})
    except Exception as e:
        log(f"live salinity {type(e).__name__} {e}")
    if "C.2" not in out["st"]:
        raise ValueError("ไม่มีค่า C.2 ล่าสุดที่ใช้ได้")
    return out


def fetch_curve():
    """ปริมาตรน้ำเทียบเกณฑ์เก็บน้ำบน-ล่างของ 4 เขื่อนหลัก (ล้าน ลบ.ม.)"""
    ids = {"200101": "bb", "200102": "sk", "100107": "kn", "100301": "ps"}
    x, days = {}, set()
    for r in big_data("get_dam"):
        k = ids.get(str(r.get("dam_id")))
        if not k:
            continue
        v, lo, hi = (float(r[a]) for a in ("dam_volume", "lrc", "urc"))
        if not (0 < v < 20000 and 0 < lo < hi < 20000):
            raise ValueError(f"เกณฑ์เก็บน้ำของ {k} ผิดปกติ")
        x[k] = [round(v, 1), round(lo, 1), round(hi, 1)]
        days.add(local_time(r["date"]).date().isoformat())
    if len(x) != 4 or len(days) != 1:
        raise ValueError("เกณฑ์เก็บน้ำไม่ครบ 4 เขื่อนหรือคนละวัน")
    return {"d": days.pop(), "x": x}


def parse_outlook(pages):
    """น้ำใช้การ 4 เขื่อน ณ 1 พ.ค. ที่กรมชลประทานคาด: [ค่ากลางสถิติ (Per50%), ใช้ฝนคาดการณ์กรมอุตุฯ (TMD)]"""
    for raw in pages:
        t = re.sub(r"\s+", " ", raw)
        if "Per50%" not in t or "(TMD)" not in t or "24,783" not in t or "18,075" not in t:
            continue
        v = [(num(a), int(b)) for a, b in re.findall(r"(\d{1,2},\d{3}) \((\d+)%\)", t)][-4:]
        if len(v) != 4:
            continue
        # ตรวจกันอ่านสลับช่อง: ร้อยละต้องตรงกับความจุ และผลต่างต้องเท่ากับน้ำก้นอ่าง
        good = all(abs(a / c * 100 - p) <= 1 for (a, p), c in zip(v, (24783, 18075, 24783, 18075)))
        if good and all(abs(v[i][0] - v[i + 1][0] - (24783 - 18075)) < 40 for i in (0, 2)):
            return [v[1][0], v[3][0]]
    raise ValueError("อ่านค่าคาดการณ์ 1 พ.ค. ไม่ได้")


def fetch_outlook(day):
    """รายงานผู้บริหารไฟล์ใหญ่ราว 20 MB จึงดึงวันละครั้ง"""
    mo = "ม.ค. ก.พ. มี.ค. เม.ย. พ.ค. มิ.ย. ก.ค. ส.ค. ก.ย. ต.ค. พ.ย. ธ.ค.".split()[day.month - 1]
    name = f"สถานการณ์น้ำผู้บริหาร {day.day} {mo}{(day.year + 543) % 100}.pdf"
    raw = get("https://water.rid.go.th/flood/news/" + urllib.parse.quote(name), tries=2, timeout=40)
    sys.path.insert(0, os.path.join(HERE, "lib"))
    import pymupdf
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        return parse_outlook(p.get_text() for p in doc)


def report_plan(raw):
    """แผนจัดสรรน้ำหน้าแล้งของลุ่มเจ้าพระยา รวมทุกกิจกรรม (ล้าน ลบ.ม.)"""
    t = re.sub(r"\s+", " ", re.sub("[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\ue000-\uf8ff\u0300-\u036f]", "", raw))
    m = re.search(r"ลมน.?าเจาพระยา ปรมาณน.?าใชการ.{0,60}?วางแผน.{0,700}?เกษตร [\d,]+", t)
    v = [num(x) for x in re.findall(r"(?:บรโภค|อน ?ๆ|อตสาหกรรม|เกษตร) ([\d,]+)", m[0])] if m else []
    return sum(v) if len(v) == 4 and 3000 < sum(v) < 20000 else None


def report_text(day):
    sys.path.insert(0, os.path.join(HERE, "lib"))
    import pymupdf
    with pymupdf.open(stream=get(f"{REPORT}{day:%d%m%Y}.pdf"), filetype="pdf") as doc:
        return " ".join(p.get_text() for p in doc)


def report_canal(raw):
    t = norm(raw)
    te, e = side(t, "ตะวนออก", r"แมนาปาสก|เขอนพระราม|ระบบสงนา")
    tw, w = side(t, "ตะวนตก", r"C\.29|อ\.บางไทร|อ\.สามโคก|5\.แผน")
    v = [gate(e, r"มโนรมย\w?\)?"), gate(e, "มหาราช"), gate(e, "คลองเลอ?กอน"),
         gate(w, r"ปตร\.มะขามเฒา-?อทอง"), gate(w, r"ปตร\.มะขามเฒา-?กระเสยว"),
         gate(w, "พลเทพ"), gate(w, "บรมธาต"), gate(w, "คลองเลอ?กอน")]
    ok = abs(sum(x or 0 for x in v[:3]) - te) <= 1 and abs(sum(x or 0 for x in v[3:]) - tw) <= 1
    return {"E": te, "W": tw, "v": v if ok else None}


def live_only():
    """รอบเสริมรายชั่วโมง: ดึงเฉพาะค่าระหว่างวันแล้วสร้างหน้าใหม่ ไม่แตะประวัติและแหล่งอื่น"""
    now = D.datetime.now(TZ)
    hist, state = load(HIST, {}), load(STATE, {})
    r = hist.get(now.date().isoformat()) or hist[max(hist)]
    try:
        state["live"] = fetch_live(now, r.get("c2_6"), r.get("up_6"))
        log("รอบเสริม " + json.dumps(state["live"].get("up"), ensure_ascii=False))
    except Exception as e:
        log(f"live {type(e).__name__} {e}")
    render(hist, state)
    return 0


def main():
    now = D.datetime.now(TZ)
    today = now.date()
    hist = load(HIST, {})
    state = load(STATE, {"latest": {}, "sources": {}})
    first = today - D.timedelta(days=REFETCH_DAYS)
    past = [D.date.fromisoformat(k) for k in hist]
    if past:
        first = min(first, max(past) + D.timedelta(days=1))
    # วันที่แหล่งใดแหล่งหนึ่งยังขาด ให้ลองใหม่ใน 14 วันล่าสุด
    for i in range(REFETCH_DAYS + 1, 15):
        day = today - D.timedelta(days=i)
        r = hist.get(day.isoformat(), {})
        if any(r.get(k) is None for k in ("c2", "E", "bv")):
            first = min(first, day)
    first = max(first, today - D.timedelta(days=MAX_CATCHUP))
    days = [first + D.timedelta(days=i) for i in range((today - first).days + 1)]

    newest = {}
    try:
        get(HYD_PAGE, tries=2, timeout=15)
        hydro = True
    except Exception as e:
        hydro = False
        log(f"เข้าเว็บไฮโดรไม่ได้ ใช้ค่า 06.00 น. จากรายงานประจำวันแทน ({type(e).__name__} {e})")
    # ค่าจากเว็บไฮโดรที่คอมในเครือข่ายไทยส่งมาให้ (send_hydro.py) ใช้เมื่อเข้าเว็บไฮโดรเองไม่ได้
    sent = {} if hydro else (load(os.path.join(HERE, "hydro.json"), None) or {}).get("days", {})
    problems = {"station": [], "dam": [], "canal": []}
    tried = {"station": len(days), "dam": len(days), "canal": 0}
    since = []
    for day in days:
        k = day.isoformat()
        rec = dict(hist.get(k, {}))
        st_err = "เข้าเว็บไฮโดรไม่ได้"
        if hydro or k in sent:
            try:
                r, latest = fetch_station(day) if hydro else (sent[k]["r"], sent[k]["l"])
                st_err = None
                if latest:
                    rec.update({a: b for a, b in r.items() if b is not None or a not in rec})
                    newest.update(latest)
                    state["sources"]["station"] = k
            except Exception as e:
                st_err = f"{type(e).__name__} {e}"
        try:
            r, big = fetch_dam(day)
            rec.update(r)
            state["dams"] = {"d": k, "x": big}
            state["sources"]["dam"] = k
        except Exception as e:
            problems["dam"].append(f"{k}: {type(e).__name__} {e}")
        recent = (today - day).days <= 1
        need_canal = rec.get("E") is None or recent
        need_station = bool(st_err) and (recent or rec.get("c2") is None)
        raw = err = None
        if need_canal or need_station:
            try:
                raw = report_text(day)
                m = report_map(raw)
                if m["st"] and k >= state.get("map", {}).get("d", ""):
                    state["map"] = {"d": k, **m, "last": last_known(state.get("map", {}).get("last"), m["st"], day)}
                dn = report_tail(raw)
                if dn is not None:
                    rec["dn"] = dn
                salt = report_salt(raw)
                if salt:
                    rec["s"] = salt
                plan = report_plan(raw) if day.month in (11, 12, 1, 2, 3, 4) else None
                if plan:
                    state["plan"] = {"season": day.year if day.month > 10 else day.year - 1, "total": plan}
            except Exception as e:
                err = f"{type(e).__name__} {e}"
        if need_canal:
            tried["canal"] += 1
            try:
                if raw is None:
                    raise ValueError(err)
                rec.update(report_canal(raw))
                state["sources"]["canal"] = k
            except Exception as e:
                problems["canal"].append(f"{k}: {e}")
        if need_station:
            r = report_station(raw) if raw else {}
            # รายงานเคยพิมพ์ผิด เช่น 2,553 แทน 253 ถ้า C.2 กระโดดจากวันก่อนเกินจริง ไม่ใช้ค่านั้น
            prev = hist.get((day - D.timedelta(days=1)).isoformat(), {}).get("c2_6")
            if r.get("c2") and prev and not 0.4 < r["c2"] / prev < 2.5:
                st_err = f"C.2 {r['c2']} ต่างจากวันก่อน {prev} มากผิดปกติ"
                r = {}
            if r.get("c2") is not None and r.get("c13") is not None and r.get("up") is not None:
                if (rec.get("hrs") or 0) <= 1:   # ไม่ทับค่าเฉลี่ยรายชั่วโมงที่มีอยู่แล้ว
                    rec.update(r, hrs=1)
                rec.update({f"{x}_6": r[x] for x in ("c2", "c13", "up", "p17", "n67") if r.get(x) is not None})
                for x, v in r.items():
                    if v is not None:
                        newest[x] = {"v": v, "h": 6, "d": k, "s": "rp"}
                state["sources"]["station"] = k
                since.append(k)
            else:
                problems["station"].append(f"{k}: {st_err}")
        elif st_err:
            tried["station"] -= 1
        if rec:
            hist[k] = rec
        time.sleep(0.2)
    try:
        state["wx"] = {"at": now.isoformat(timespec="minutes"), **fetch_weather()}
    except Exception as e:   # ใช้พยากรณ์รอบก่อนต่อไป หน้าเว็บบอกเวลาที่ดึงไว้
        log(f"weather {type(e).__name__} {e}")
    # สองชุดนี้เป็นข้อมูลประกอบ ถ้าดึงไม่ได้ให้คงค่ารอบก่อนไว้ หน้าเว็บบอกเวลาของค่าเอง
    for key, job in (("live", lambda: fetch_live(now, *(hist.get(today.isoformat(), {}).get(x) for x in ("c2_6", "up_6")))), ("curve", fetch_curve)):
        try:
            state[key] = job()
        except Exception as e:
            log(f"{key} {type(e).__name__} {e}")
    if today.month in (11, 12, 1, 2, 3, 4):
        season = today.year if today.month > 10 else today.year - 1
        if state.get("plan"):
            state["plan"]["divert"] = DIVERT.get(state["plan"]["season"])
        for day in (today, today - D.timedelta(days=1)):
            if state.get("outlook", {}).get("d", "") >= day.isoformat():
                break
            try:
                state["outlook"] = {"d": day.isoformat(), "season": season, "v": fetch_outlook(day)}
                break
            except Exception as e:   # คงค่าเดิมไว้ หน้าเว็บบอกวันที่ของรายงาน
                log(f"outlook {day} {type(e).__name__} {e}")
    # เติมน้ำที่สิริกิติ์ปล่อยย้อนหลังให้ครบฤดูแล้ง ทำจริงเฉพาะครั้งแรกหรือวันที่ขาด
    if today.month in (11, 12, 1, 2, 3, 4):
        y = today.year if today.month > 10 else today.year - 1
        miss = [k for k in hist if k >= f"{y}-11-01" and hist[k].get("bo") is not None and hist[k].get("so") is None]
        for k in miss[:200]:
            try:
                hist[k]["so"] = fetch_dam(D.date.fromisoformat(k))[0]["so"]
            except Exception as e:
                log(f"sirikit {k} {type(e).__name__} {e}")
                break
    for x, v in newest.items():
        old = state["latest"].get(x)
        if not old or (v["d"], v["h"]) >= (old["d"], old["h"]):
            state["latest"][x] = v
    # หน้าเว็บใช้บอกว่าตั้งแต่วันไหนที่ค่าสถานีเป็นค่า 06.00 น. ไม่ใช่ค่าเฉลี่ยทั้งวัน
    if hydro:
        state.pop("report_since", None)
    else:
        only6 = [k for k in since if hist[k].get("hrs") == 1]
        if only6:
            state.setdefault("report_since", only6[0])
        # วันที่ได้ค่าจากเว็บไฮโดรมาเติมแล้ว ไม่นับเป็นวันที่ใช้ค่า 06.00 น.
        left = [k for k in sorted(hist) if k >= state.get("report_since", "9") and hist[k].get("hrs") == 1]
        state.pop("report_since", None)
        if left:
            state["report_since"] = left[0]
    # แจ้งเตือนเฉพาะแหล่งที่ดึงไม่สำเร็จทุกครั้งในรอบนี้
    state["failed"] = [s for s, p in problems.items() if p and len(p) >= tried[s]]
    # ถ้าล่มทุกแหล่ง คงเวลาอัปเดตเดิมไว้ เพื่อไม่ให้ดูเหมือนข้อมูลใหม่
    if len(state["failed"]) < 3 or "updated" not in state:
        state["updated"] = now.isoformat(timespec="minutes")
    for s, p in problems.items():
        for x in p:
            log(f"{s} {x}")

    hist = dict(sorted(hist.items()))
    # หนึ่งวันต่อหนึ่งบรรทัด เพื่อให้ประวัติบน GitHub โตช้า
    save(HIST, "{\n" + ",\n".join(f'"{k}":' + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                                  for k, v in hist.items()) + "\n}\n")
    save(STATE, json.dumps(state, ensure_ascii=False, indent=1))
    render(hist, state)
    log(f"เสร็จ {len(days)} วัน ถึง {days[-1]} แหล่งที่ล้มเหลว: {state['failed'] or 'ไม่มี'}")
    if len(state["failed"]) == 3:
        return 1
    return 0 if publish() else 2


def publish():
    """อัปโหลดเฉพาะ dashboard.html ขึ้น GitHub Pages ถ้าตั้งค่า publish.json ไว้"""
    cfg = load(os.path.join(HERE, "publish.json"), None)
    if not cfg:
        return True
    gh = shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"
    url = f"repos/{cfg['repo']}/contents/index.html"

    def call(*args, body=None):
        return subprocess.run([gh, "api", *args], input=body, capture_output=True, text=True, encoding="utf-8",
                              timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        old = call(url, "--jq", ".sha")
        if old.returncode and "404" not in old.stderr:
            raise RuntimeError(old.stderr.strip()[:200])
        who = {"name": "dashboard-bot", "email": "noreply@example.com"}  # ไม่ให้อีเมลเจ้าของบัญชีติดไปกับประวัติ
        with open(PAGE, "rb") as f:
            body = {"message": f"update {D.datetime.now(TZ):%Y-%m-%d %H:%M}", "author": who, "committer": who,
                    "content": base64.b64encode(f.read()).decode()}
        if not old.returncode:
            body["sha"] = old.stdout.strip()
        new = call("-X", "PUT", url, "--input", "-", "--silent", body=json.dumps(body))
        if new.returncode:
            raise RuntimeError(new.stderr.strip()[:200])
        log("อัปโหลดหน้าเว็บแล้ว")
        return True
    except Exception as e:
        log(f"อัปโหลดหน้าเว็บไม่สำเร็จ {type(e).__name__}: {e}")
        return False


def render(hist, state):
    start = D.date.fromisoformat(min(hist))
    n = (D.date.fromisoformat(max(hist)) - start).days + 1
    rows = [hist.get((start + D.timedelta(days=i)).isoformat(), {}) for i in range(n)]
    cols = {k: [r.get(k) for r in rows] for k in
            ("p17", "n67", "c2", "c13", "up", "hrs", "c2_6", "c13_6", "up_6", "p17_6", "n67_6", "dn", "E", "W", "bo", "so", "bp", "bv", "u4", "o4")}
    cols["v"] = [r.get("v") for r in rows[-40:]]
    cols["s"] = [r.get("s") for r in rows[-60:]]
    # ตารางน้ำทำนายของกรมอุทกศาสตร์ โหลดเก็บไว้ปีละครั้งใน tide.json
    tide = load(os.path.join(HERE, "tide.json"), {})
    t0 = D.date.fromisoformat(max(hist))
    tide = {k: tide[k] for k in ((t0 + D.timedelta(days=i)).isoformat() for i in range(15)) if k in tide}
    # แผนจัดสรรน้ำรายสัปดาห์ของภูมิพล + สิริกิติ์ ใส่ปีละครั้งใน plan.json
    season = str(t0.year if t0.month > 10 else t0.year - 1)
    pw = load(os.path.join(HERE, "plan.json"), {}).get(season)
    # ค่าสัมประสิทธิ์คาดการณ์ C.2 ฝึกจากค่า 06.00 น. ปี 2565-2569
    fc = load(os.path.join(HERE, "forecast.json"), None)
    # แผนระบายรายวันของสัปดาห์ (ภูมิพล สิริกิติ์) ใส่เองใน week.json
    wd = load(os.path.join(HERE, "week.json"), None)
    data = json.dumps({"start": start.isoformat(), "n": n, "cols": cols, "state": state, "tide": tide, "pw": pw, "fc": fc, "wd": wd},
                      ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    with open(TEMPLATE, encoding="utf-8") as f:
        save(PAGE, f.read().replace("/*DATA*/null", data))


if __name__ == "__main__":
    try:
        sys.exit(live_only() if "--live" in sys.argv else main())
    except Exception as e:
        log(f"ผิดพลาด {type(e).__name__}: {e}")
        raise
