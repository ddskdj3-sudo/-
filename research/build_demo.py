"""재생 결과를 담은 단독 HTML(미리보기용)."""
import os, sys
R = os.path.join(os.path.dirname(__file__), "..", "web")
rd = lambda p: open(os.path.join(R, p), encoding="utf-8").read()
data = open(sys.argv[1], encoding="utf-8").read().replace("</", "<\\/")
h = rd("index.html")
h = h.replace('<script src="config.js"></script>', f'<script>window.CFG={{live:false}};window.DATA={data}</script>')
h = h.replace('<script src="vendor/lightweight-charts.standalone.production.js"></script>', "<script>" + rd("vendor/lightweight-charts.standalone.production.js") + "</script>")
h = h.replace("</title>", '</title>\n<meta name="claude:search" content="비트코인 모의투자 대시보드. 과거 실제 업비트 데이터를 엔진으로 재생한 화면으로 캔들 차트, 가상 거래, 단순보유 비교, 일일 보고서를 보여주는 어두운 화면. Paper trading dashboard replay.">', 1)
open(sys.argv[2], "w", encoding="utf-8").write(h)
