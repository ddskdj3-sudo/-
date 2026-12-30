"""가상 계좌 6개. 서로 다른 DB를 쓰므로 한 계좌의 문제가 다른 계좌에 번지지 않는다."""
import json, math, os
from trader import config as C, strategy as S
from trader.engine import Engine
from trader.stats import summary
from trader.store import Store
from . import families as FM

NAMES = {"A": "기존 전략", "B": "멀티 에이전트", "C": "적응형 학습", "D": "기술 지표 전용", "E": "단순 보유", "F": "고수익 도전", "G": "격리마진 선물", "H": "멀티 에이전트 선물", "I": "Claude 자율 투자"}
FUT_FILES = {"G": "g1", "H": "h1"}
FILES = {"C": "c1", "D": "d1", "E": "e1", "F": "f1"}
ANCHOR = 1704067200   # 2024-01-01. 적응형 계좌가 후보들을 가상으로 돌리기 시작하는 고정 시점


class LabEngine(Engine):
    long = None   # 적응형 전용: 2024년부터 이어지는 4시간봉

    def judge(self, F, i, pos, now, Q):
        if self.p["family"] == "adaptive":
            G = self.long()
            if G.t[-1] != F.t[i]:
                raise RuntimeError("학습 자료의 마지막 봉이 맞지 않음")
            return FM.f_adaptive(G, len(G) - 1, pos, self.p)
        a, f, R = FM.decide(F, i, pos, self.p)
        lim = self.p.get("max_dd")
        if a == "BUY" and lim:
            m = summary(self.s)["mdd"]
            if m > lim:
                return "WAIT", 0.0, R + [("손실 한도", False, f"최대 낙폭 {m:.1%}가 한도 {lim:.0%}를 넘어 새 매수를 중단")]
        return a, f, R


def open_all(d, client, long, safety=None):
    out, err = {}, {}
    for k, v in FILES.items():
        try:
            with open(os.path.join(C.ROOT, "strategies", v + ".json"), encoding="utf-8") as f:
                e = LabEngine(Store(os.path.join(d, v + ".db")), client, json.load(f), safety=safety)
            e.long, e.acct = long, k
            out[k] = e
        except Exception as x:
            err[k] = f"{type(x).__name__}"
    return out, err


def metrics(e, since=None):
    """순위표용 지표. since를 주면 그 시각 이후의 같은 구간으로 비교한다."""
    m = summary(e.s)
    q = [(r["ts"], r["value"], r["hold"]) for r in e.s.q("SELECT ts,value,hold FROM equity ORDER BY ts")]
    P = [r["pnl_cent"] / 100 for r in e.s.q("SELECT pnl_cent FROM trades WHERE side='SELL'")]
    g, l = sum(x for x in P if x > 0), -sum(x for x in P if x < 0)
    out = {**{k: m[k] for k in ("value", "ret", "hold_ret", "mdd", "win_rate", "closed", "n_trades", "fees", "realized", "unrealized", "day_pnl", "week_pnl", "month_pnl")}, "day": m["day_pnl"] / m["day_base"], "week": m["week_pnl"] / m["week_base"], "month": m["month_pnl"] / m["month_base"],
           "pf": round(g / l, 2) if l else None, "start": e.s.meta("start"), "sharpe": None, "common": None}
    D = {}
    for t, v, _ in q:
        D[int((t + C.KST) // 86400)] = v     # 하루의 마지막 자산
    v = [D[k] for k in sorted(D)]
    r = [b / a - 1 for a, b in zip(v, v[1:])]
    if len(r) >= 20:      # 20일이 안 되면 위험 대비 성과를 숫자로 만들지 않는다
        mu = sum(r) / len(r); sd = math.sqrt(sum((x - mu) ** 2 for x in r) / len(r))
        out["sharpe"] = round(mu / sd * math.sqrt(365), 2) if sd > 1e-9 else 0.0
    if since and q:
        a = [x for x in q if x[0] >= since - 900]     # 같은 실행에서 기록된 값끼리 맞춘다
        if a:
            pk, dd = a[0][1], 0
            for x in a:
                pk = max(pk, x[1]); dd = max(dd, 1 - x[1] / pk)
            out["common"] = {"ret": a[-1][1] / a[0][1] - 1, "mdd": dd}
    return out


def by_market(e, since):
    """비트코인이 하루 1% 넘게 오른 날·내린 날·그 사이로 나눈 하루 평균 수익률."""
    D = {}
    for r in e.s.q("SELECT ts,price,value FROM equity WHERE ts>=? ORDER BY ts", since):
        D[int((r["ts"] + C.KST) // 86400)] = (r["price"], r["value"])
    k = sorted(D); o = {"상승일": [], "횡보일": [], "하락일": []}
    for a, b in zip(k, k[1:]):
        if b == a + 1 and D[a][1]:
            m = D[b][0] / D[a][0] - 1; o["상승일" if m > .01 else "하락일" if m < -.01 else "횡보일"].append(D[b][1] / D[a][1] - 1)
    return {x: {"n": len(v), "avg": sum(v) / len(v) if v else None} for x, v in o.items()}


def versus(accts):
    """현물 6개와 선물 2개를 완전히 같은 시간 구간에서 비교. 선물은 원화→USDT 환전 비용과 환율 변화까지 포함한 원화 기준."""
    T = table(accts)
    for r in T["rows"]:
        e = next(e for k, _, e in accts if k == r["id"])
        r["fut"] = e.fut
        r.update({"liqs": 0, "funding": 0.0, "survive": ((e.s.meta("finished") or e.s.one("SELECT MAX(ts) FROM equity") or r["start"]) - r["start"]) / 86400, "ret_usdt": None, "fx_ret": None})
        if e.fut:
            i = e.info()
            r.update(liqs=i["liqs"], funding=i["funding"], survive=i["survive"], ret_usdt=i["usdt"] / i["usdt0"] - 1 if i["usdt"] is not None else None, fx_ret=i["fx"] / i["fx0"] - 1 if i["fx"] else None)
        r["market"] = by_market(e, T["since"])
    n = min((r["closed"] for r in T["rows"] if r["fut"]), default=0)
    T["uncertain"] = f"선물 계좌의 완료 거래가 가장 적은 쪽은 {n}건입니다. 거래 30건과 90일이 쌓이기 전에는 현물과 선물 가운데 무엇이 나은지 통계로 말할 수 없습니다."
    return T


def table(accts):
    """[(기호, 이름, 엔진)] → 순위표. 공통 구간 = 가장 늦게 시작한 계좌 이후."""
    A = [(k, n, e) for k, n, e in accts if e.s.meta("start")]
    if not A:
        return {"rows": [], "since": None}
    since = max(e.s.meta("start") for _, _, e in A)
    rows = [{"id": k, "name": n, "version": e.st["version"], "strategy": e.st["name"], **metrics(e, since)} for k, n, e in A]
    rows.sort(key=lambda r: -(r["common"]["ret"] if r["common"] else -9))
    days = (max(e.s.one("SELECT MAX(ts) FROM equity") or 0 for _, _, e in A) - since) / 86400
    mc = min((r["closed"] for r in rows if r["id"] != "E"), default=0)
    return {"rows": rows, "since": since, "days": round(days, 2), "enough": days >= 90 and mc >= 30,
            "note": f"공통 구간 {days:.1f}일, 완료 거래가 가장 적은 계좌 {mc}건. 90일과 30건이 되기 전에는 순위가 실력을 뜻하지 않습니다."}
