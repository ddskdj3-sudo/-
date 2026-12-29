"""필수 안전 시험을 실행하고 한국어 점검표를 만든다: python3 ops/safety_report.py [저장할 파일]"""
import ast, os, re, subprocess, sys, tempfile, xml.etree.ElementTree as ET
R = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
x = os.path.join(tempfile.mkdtemp(), "r.xml")
subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_safety.py", "--junitxml", x], cwd=R, stdout=subprocess.DEVNULL)
D = {n.name: ast.get_docstring(n) for n in ast.parse(open(os.path.join(R, "tests/test_safety.py"), encoding="utf-8").read()).body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")}
got = {c.get("name"): "FAIL" if c.find("failure") is not None or c.find("error") is not None else "PASS" for c in ET.parse(x).iter("testcase")}
L = ["| 시험 | 결과 |", "|---|---|"] + [f"| {t} | {got.get(n, 'FAIL(실행되지 않음)')} |" for n, t in D.items()]
print("\n".join(L))
if len(sys.argv) > 1:
    open(sys.argv[1], "w", encoding="utf-8").write("# 안전 시험 점검표\n\n가상 상황에서 규칙대로 움직였는지 확인한 결과이며, 실제 매매의 안전을 보장하지 않습니다.\n\n" + "\n".join(L) + "\n")
sys.exit(any(got.get(n) != "PASS" for n in D))
