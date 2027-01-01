"""Проверка кейсов после правки cases_data.py:  python check_cases.py
Показывает для каждого кейса «отдачу» (во сколько раз возвращается цена монетами; билеты считаются как 93% цены кейса),
сколько ₽ в среднем выпадает за одно открытие и сколько XP. Платные кейсы должны быть ≈ 0.88–0.97, иначе монет станет слишком много."""
import cases_data as cd


def coins_ev(c):
    tot = 0.0
    for w, _, _, rw in c["loot"]:
        v = 0.0
        for r in rw:
            if r[0] == "coins":
                v += (r[1] + r[2]) / 2
            elif r[0] == "ticket":
                v += r[2] * cd.CASE_BY_KEY[r[1]]["price"] * 0.93
        tot += w * v
    return tot / c["total_w"]


def avg(c, kind):
    tot = 0.0
    for w, _, _, rw in c["loot"]:
        for r in rw:
            if r[0] == kind:
                tot += w * ((r[1] + r[2]) / 2 if kind == "xp" else r[1])
    return tot / c["total_w"]


print(f"{'кейс':10} {'цена':>7} {'отдача':>8} {'₽/открытие':>11} {'XP/открытие':>12}")
for c in cd.CASES:
    ev = coins_ev(c)
    ratio = f"{ev / c['price']:.3f}" if c["price"] else "free"
    flag = "  ⚠️ много" if c["price"] and ev / c["price"] > 1.0 else ""
    print(f"{c['key']:10} {c['price']:>7} {ratio:>8} {avg(c, 'rub'):>11.3f} {avg(c, 'xp') + c['xp']:>12.1f}{flag}")
print(f"\nКейсов: {len(cd.CASES)}, предметов: {len(cd.ITEMS)}, наборов: {len(cd.ITEM_SETS)}")
