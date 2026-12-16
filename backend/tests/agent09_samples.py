"""Hand labels established before running the three classifiers."""
CASES = [
    ("The battery drains too fast.", ["runtime"]),
    ("Der Akku hält nur kurz.", ["runtime"]),
    ("電池の持ちが悪い。", ["runtime"]),
    ("Fully charged in the morning, dead before lunch.", ["runtime"]),
    ("Morgens voll geladen, mittags schon leer.", ["runtime"]),
    ("満充電なのに昼まで持たない。", ["runtime"]),
    ("The battery won't charge.", ["charging"]),
    ("Der Akku lädt nicht.", ["charging"]),
    ("充電できない。", ["charging"]),
    ("Battery life is fine, but the box arrived crushed.", ["package"]),
    ("续航没问题，是包装破损。", ["package"]),
    ("The box was torn and the screen was scratched.", ["package", "scratch"]),
    ("The zipper is stuck.", ["zipper"]),
    ("It is too wide.", ["size"]),
    ("The package was intact, but the product overheats.", ["safety"]),
]
