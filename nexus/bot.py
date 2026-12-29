"""텔레그램: 허용된 사용자 1명의 개인 대화만 처리한다. 명령과 한국어 질문을 규칙으로 해석하고, 저장된 기록으로만 답한다."""
import json, os, re, time, urllib.error, urllib.request, uuid

API = "https://api.telegram.org/bot"
COMMANDS = [("start", "시작"), ("status", "전체 시스템 상태"), ("balance", "현재 가상 자산"), ("profit", "누적 수익률"), ("today", "오늘 수익"), ("weekly", "주간 수익"),
            ("monthly", "월간 수익"), ("chart", "자산 변화 그래프"), ("price", "현재 비트코인 가격"), ("agents", "에이전트별 분석 상태"), ("meeting", "최근 AI 회의 결과"),
            ("news", "주요 글로벌 뉴스"), ("positions", "현재 보유 자산"), ("history", "최근 거래 기록"), ("risk", "위험도 분석"), ("strategy", "현재 매매 전략"), ("why", "최근 판단 이유"),
            ("report", "종합 보고서"), ("cost", "운영 비용 및 무료 한도"), ("ranking", "전략별 수익률 순위"), ("compare", "모든 가상 계좌 비교"), ("lasttrade", "마지막 매매 상세 분석"), ("learning", "현재 학습 현황"), ("research", "진행 중인 전략 연구"), ("memory", "누적 매매 경험"),
            ("backtest", "백테스트 결과"), ("mistakes", "최근 실패 원인"), ("lessons", "검증된 학습 결과"), ("improvement", "실제 성능 개선 내역"), ("agentscore", "에이전트별 성과"), ("drawdown", "최대 낙폭"),
            ("benchmark", "비트코인 단순 보유 비교"), ("health", "전체 시스템 상태"), ("audit", "실제 AI 사용 여부 및 데이터 출처"), ("pause", "새 진입만 중지"), ("resume", "매매 재개(확인번호 필요)"), ("stop", "긴급 정지: 자동매매 전체 중지"),
            ("lock", "잠금: GitHub에서만 해제 가능"), ("close", "보유분 전체 정리(확인번호 필요)"), ("safety", "안전 상태"), ("limits", "안전 한도"), ("exposure", "계좌별 노출 금액"), ("liquidation", "청산 위험"), ("liquidations", "강제청산 기록"),
            ("spot", "현물 계좌"), ("futures", "선물 계좌"), ("versus", "현물과 선물 비교"), ("survival", "계좌 생존 현황"),
            ("claude", "최근 실제 Claude 분석"), ("aiportfolio", "Claude 계좌 성과"), ("aidecision", "최근 Claude 투자 판단"), ("aimemory", "Claude의 누적 교훈과 예측 성적"), ("ailearning", "Claude의 최근 연구와 평가"), ("aicompare", "Claude와 알고리즘 비교"), ("aistatus", "Claude 연결 상태")]

# 위에서부터 검사한다. 중지·재개는 질문으로 오해하지 않도록 명령형 문장만 인정한다.
INTENTS = [
    ("confirm", r"^(확인|재개 ?확인|정리 ?확인|청산 ?확인)? ?\d{6}$"), ("lock", r"잠금(해|시켜|하자|$)|잠가"), ("close", r"^(보유분|포지션|전부|전체|다) ?(정리|청산|닫아|팔아)|다 팔아"),
    ("stop", r"긴급 ?정지(해|시켜|하자|$)|(매매|거래|전부|다|당장) ?(멈춰|중단해|정지해)"), ("pause", r"일시 ?(중지|정지)(해|시켜|하자|$)|잠깐 ?(멈춰|쉬어)"),
    ("resume", r"(재개|다시 ?시작)(해|시켜|하자|$)"),
    ("aistatus", r"(클로드|claude).*(연결|상태|작동|돌아가|예약)"), ("aicompare", r"(클로드|claude).*(비교|알고리즘|나아|낫)"), ("aimemory", r"(클로드|claude).*(기억|교훈|배운)"), ("ailearning", r"(클로드|claude).*(연구|학습|가설)"), ("aiportfolio", r"(클로드|claude).*(수익|성과|계좌|자산|벌)"),
    ("aidecision", r"(클로드|claude).*(판단|결정|매수|매도|샀|팔)"), ("claude", r"클로드|claude"),
    ("loss", r"(손실|손해|마이너스|잃).*(원인|이유|왜|뭐)|왜.*(손실|손해|마이너스|잃|떨어졌)"), ("why", r"왜|이유|근거"),
    ("audit", r"(진짜|실제).*(ai|인공지능)|언어 ?모델|자료 ?출처|데이터 ?출처"), ("lasttrade", r"마지막.*(매매|거래)|방금.*(매매|거래)|복기"), ("ranking", r"순위|랭킹|(제일|가장).*(잘|좋은|수익)|1등"),
    ("agentscore", r"에이전트.*(성적|성과|점수|맞)|누가.*맞"), ("mistakes", r"실수|실패"), ("lessons", r"배운|교훈"), ("improvement", r"개선"), ("backtest", r"백테스트|과거 ?성적"), ("research", r"연구|가설|실험 ?중"), ("learning", r"학습"), ("memory", r"기억|경험"),
    ("versus", r"(현물|선물).*(비교|vs|나아|낫)"), ("liquidations", r"청산.*(기록|몇|횟수|당했)"), ("liquidation", r"청산"), ("limits", r"안전 ?한도|손실 ?한도"), ("safety", r"안전"), ("exposure", r"노출"), ("survival", r"생존|살아 ?남"), ("futures", r"선물|레버리지"), ("spot", r"현물"),
    ("compare", r"계좌.*비교|모든 ?계좌|전체 ?계좌"), ("benchmark", r"단순 ?보유|존버"),
    ("cost", r"운영 ?비|비용|요금|한도|돈 ?나가"), ("status", r"서버|시스템|정상|돌아가|작동|살아"), ("agents", r"에이전트|분석가들|무슨 생각|의견"),
    ("meeting", r"회의"), ("news", r"뉴스|소식|기사"), ("chart", r"그래프|차트"), ("history", r"(매매|거래) ?(기록|내역)|최근 ?(매매|거래)|뭐 ?샀|팔았"),
    ("risk", r"위험|리스크|낙폭"), ("strategy", r"전략"), ("market", r"시장 ?상황|시황|장 ?어때|분위기"),
    ("today", r"오늘.*(수익|벌|얼마|손익|퍼센트)|오늘 ?어때"), ("weekly", r"이번 ?주|주간|일주일"), ("monthly", r"이번 ?달|이달|월간|한 ?달"),
    ("price", r"(비트코인|비트|btc).*(가격|얼마|시세)|시세|현재가"), ("positions", r"보유|갖고|가지고|몇 ?개"), ("profit", r"수익|벌었|손익|퍼센트|몇 ?프로"),
    ("balance", r"자산|잔고|잔액|총액|얼마 ?(있|남)|현금"), ("report", r"보고서|요약|정리해"), ("start", r"도움|명령|뭐 ?할 ?수|안녕|사용법")]


def intent(text):
    t = text.strip().lower()
    m = re.match(r"/([a-z]+)", t)
    if m:
        return m[1] if m[1] in dict(COMMANDS) else None
    t = re.sub(r"[?!.~,]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return next((n for n, p in INTENTS if re.search(p, t)), None)


class Bot:
    def __init__(self, db, now=time.time):
        self.db, self.now = db, now
        self.tok, self.uid = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_USER_ID", "").strip()
        self.on = bool(self.tok and self.uid)
        self.base, self.stranger = db.get("tg_offset", 0), None

    def call(self, method, data=None, photo=None):
        """실패해도 토큰이 들어 있는 주소는 절대 출력하지 않는다."""
        if photo:
            b = uuid.uuid4().hex
            body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in data.items())
            body += f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="chart.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + photo + f"\r\n--{b}--\r\n".encode()
            ct = "multipart/form-data; boundary=" + b
        else:
            body, ct = json.dumps(data or {}).encode(), "application/json"
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{API}{self.tok}/{method}", body, {"Content-Type": ct}), timeout=20) as r:
                out = json.load(r)
            self.db.set("tg_health", {"ts": self.now(), "ok": True, "err": None})
            return out.get("result")
        except (urllib.error.URLError, OSError, ValueError) as e:
            err = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
            self.db.set("tg_health", {"ts": self.now(), "ok": False, "err": err})
            return None

    def send(self, text):
        ok = True
        for i in range(0, len(text), 3900):
            ok = self.call("sendMessage", {"chat_id": self.uid, "text": text[i:i + 3900], "disable_web_page_preview": True}) is not None and ok
        return ok

    def once(self, key, text):
        """같은 알림번호는 한 번만 보낸다. 실패하면 보낼 때까지 실행마다 다시 시도하고 횟수를 남긴다."""
        if not self.on or self.db.one("SELECT 1 FROM sent WHERE k=?", key):
            return False
        n = self.now()
        self.db.db.execute("INSERT INTO outbox VALUES(?,?,1,?,NULL) ON CONFLICT(k) DO UPDATE SET tries=tries+1,last_ts=excluded.last_ts", (key, n, n))
        if self.send((text() if callable(text) else text) + f"\n\n알림번호 {key}"):
            self.db.db.execute("INSERT OR IGNORE INTO sent VALUES(?,?)", (key, self.now()))
            self.db.db.execute("UPDATE outbox SET sent_ts=? WHERE k=?", (self.now(), key))
            return True
        return False

    def poll(self):
        """새 메시지 [(update_id, 시각, 문장)]. 허용되지 않은 사용자의 메시지는 읽지 않고 버린다."""
        if not self.tok:
            return []
        off = self.base = self.db.get("tg_offset", 0)
        ups = self.call("getUpdates", {"offset": off, "timeout": 0, "limit": 30, "allowed_updates": ["message"]}) or []
        out, strangers = [], 0
        for u in ups:
            off = max(off, u["update_id"] + 1)
            m = u.get("message") or {}
            fr, chat = str((m.get("from") or {}).get("id", "")), m.get("chat") or {}
            if chat.get("type") != "private":
                continue
            if not self.uid:   # 설정 1단계: 본인 ID를 알려주기만 한다
                if (m.get("text") or "").startswith("/start"):
                    self.call("sendMessage", {"chat_id": chat["id"], "text": f"회원님의 텔레그램 ID는 {fr} 입니다.\nGitHub 저장소의 Secrets에 TELEGRAM_USER_ID 이름으로 등록해 주세요."})
                continue
            if fr == self.uid and str(chat.get("id")) == self.uid and m.get("text"):
                out.append((u["update_id"], m.get("date", 0), m["text"][:500]))
            elif fr != self.uid:
                strangers += 1
        if strangers and self.stranger:
            self.stranger(strangers)      # 누구인지는 공개 기록에 남기지 않고 횟수만 센다
        if ups:
            self.db.set("tg_offset", off)
        if self.on and not self.db.get("tg_menu4"):
            if self.call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS], "scope": {"type": "all_private_chats"}}):
                self.db.set("tg_menu4", 1)
        return out[-15:]

    def peek(self):
        """주문 직전 확인용. 이번 실행이 시작된 뒤 새로 온 소유자 메시지만 본다. 메시지는 소비하지 않는다."""
        from safety import Unverified
        ups = self.call("getUpdates", {"offset": self.base, "timeout": 0, "limit": 100, "allowed_updates": ["message"]})
        if ups is None:
            raise Unverified("텔레그램 응답 없음")
        off = self.db.get("tg_offset", 0)
        return [(u["update_id"], m.get("date", 0), m["text"][:500]) for u in ups for m in [u.get("message") or {}] if u["update_id"] >= off and (m.get("chat") or {}).get("type") == "private" and str((m.get("from") or {}).get("id", "")) == self.uid and str(m["chat"].get("id")) == self.uid and m.get("text")]
