from pathlib import Path
p = Path(__file__).resolve().parents[1] / ".env"
text = p.read_bytes().decode("utf-8", errors="replace")
text = text.replace("\r\n", "\n").replace("\r", "\n")
lines = []
for line in text.split("\n"):
    if line.startswith("STRIPE_SECRET_KEY_BOB="):
        _, _, v = line.partition("=")
        v = v.strip().strip('"')
        lines.append("STRIPE_SECRET_KEY_BOB=" + v)
    elif line.strip():
        lines.append(line.rstrip())
p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
print("ok")