"""자산 그래프 전용 프로그램. 표준 입력의 숫자만 받고 PNG를 돌려준다. 텔레그램·GitHub 비밀값은 이 프로그램에 전달되지 않는다."""
import datetime as dt, io, json, sys
sys.path.insert(0, sys.argv[1])
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
d = json.load(sys.stdin)
x = [dt.datetime.fromtimestamp(t + 32400, dt.timezone.utc).replace(tzinfo=None) for t in d["t"]]
f, a = plt.subplots(figsize=(8, 4.5), dpi=130, facecolor="#0d0f10"); a.set_facecolor("#0d0f10")
a.plot(x, d["hold"], color="#9887ef", lw=1.8, label="Buy & Hold"); a.plot(x, d["value"], color="#d28e05", lw=2, label="Strategy v1")
a.axhline(d["start"], color="#777", lw=.8, ls="--"); a.tick_params(colors="#bbb"); a.grid(axis="y", color="#26292b")
for s in a.spines.values():
    s.set_visible(False)
a.yaxis.set_major_formatter(lambda v, _: f"{v:,.0f}"); a.set_title("PAPER TRADING (KRW)", color="#eee", loc="left"); a.legend(frameon=False, labelcolor="#ddd")
f.autofmt_xdate(); b = io.BytesIO(); f.savefig(b, format="png", bbox_inches="tight"); sys.stdout.buffer.write(b.getvalue())
