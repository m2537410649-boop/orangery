import os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAD = os.path.dirname(ROOT)                                    # 倉庫根目錄（工程量/ 的上一層）：讀牆、房間用它的 tools/plan.py
REF = os.path.join(CAD, '参考图纸')
