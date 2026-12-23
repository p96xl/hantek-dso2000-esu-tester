# ESU Switchable Load Bank — BOM (relay build, manual toggles, no µC yet)

Switchable non-inductive resistive load for ESU output testing. Series-bypass
topology: resistors wired in one series chain, each relay **shorts out** its own
resistor when energized. A hardwired base resistor guarantees the load can never
reach 0 Ω. Front-panel toggles switch the 12 V relay coils — the tech never
touches anything above 12 V.

**Switch load ONLY with the ESU idle.** Relays select the load cold; they are
NOT rated to interrupt live RF. Panel label: **IDLE BEFORE SWITCHING.**

Inventory this build assumes: **1× 50 Ω, 4× 100 Ω, 1× 500 Ω, 1× 5 kΩ** (all
300 W+ non-inductive). One 100 Ω is the hardwired base; the other six resistors
each get a relay.

---

## Two facts that make this safe (read before building)

1. **A bypassed (energized) relay holds ~0 V across its contacts.** It's a
   closed switch — it carries current but does not "hold" the circuit voltage.
   The kV only ever appears across the ONE open contact whose resistor is in
   circuit. Pick that resistor's relay to match (5 kΩ → HV reed relay).
2. **A small resistor cannot develop kV.** Voltage divides by resistance in a
   series chain. 50 Ω drops ~1 %, the 5 kΩ drops ~95 %. To put 1 kV across 50 Ω
   needs 20 A / 20 kW; the ESU makes 300 W. Physics caps each low-ohm relay at
   `I × its own R` ≈ tens of volts, worst case.

**Chain order = biggest resistor nearest ACTIVE (descending to RETURN).** This
parks the whole high-voltage region at the active end, inside the 15 kV-isolated
reed relay. Everything downstream sits near RETURN potential, so the cheap
G2RLs see low voltage both across contacts AND relative to ground (common mode).

---

## How it works

```
ESU ACTIVE
    │
    ●──────────┐
  [ 5 kΩ ]   K6 (NO)   ← HV reed relay (HM12). Highest voltage-dropper, active end.
    ●──────────┘          Its OPEN contact holds the kV when 5k is in circuit — by design.
    ●──────────┐
  [500 Ω ]   K5 (NO)   ← see coag-peak note
    ●──────────┘
    ●──────────┐
  [100 Ω ]   K4 (NO)
    ●──────────┘
    ●──────────┐
  [100 Ω ]   K3 (NO)
    ●──────────┘
    ●──────────┐
  [100 Ω ]   K2 (NO)
    ●──────────┘
    ●──────────┐
  [ 50 Ω ]   K1 (NO)   ← lowest voltage, nearest return
    ●──────────┘
    │
  [100 Ω base]         ← hardwired, no relay. Load floor = 100 Ω, never 0.
    │
ESU RETURN

Relay energized (coil ON)  = contact CLOSED = resistor bypassed (removed)
Relay de-energized (coil OFF) = contact OPEN = resistor IN circuit
```

Coil circuit (per relay), all on the isolated 12 V side:

```
+12V ──[panel toggle]──┬── relay coil ── 0V
                       │
                    [flyback diode]   (band/cathode to +12V, anode to 0V side)
```

**Fail-safe:** lose power / all toggles off → every coil de-energizes → every
resistor drops INTO circuit → load = MAXIMUM (5850 Ω) → minimum current. Never
fails toward a short.

**Panel logic:** wire/label so toggle **ON = resistor bypassed (removed)**.
Load = 100 base + sum of every resistor whose toggle is OFF. Legend each toggle
with its resistor value.

---

## Achievable loads (base 100 Ω + switched resistors)

32 distinct loads. Series addition is commutative — chain order doesn't change
totals, only where the voltage sits. The three 100 Ω are interchangeable.

### Low range — 5 kΩ (K6) bypassed

| Total Ω | Resistors switched IN (besides base) |
|---|---|
| 100 | — (base only) |
| 150 | 50 |
| 200 | 100 |
| 250 | 50 + 100 |
| 300 | 100 + 100 |
| 350 | 50 + 100 + 100 |
| 400 | 100 + 100 + 100 |
| 450 | 50 + 100 + 100 + 100 |
| *500, 550* | **NOT reachable — see gap note** |
| 600 | 500 |
| 650 | 500 + 50 |
| 700 | 500 + 100 |
| 750 | 500 + 50 + 100 |
| 800 | 500 + 100 + 100 |
| 850 | 500 + 50 + 100 + 100 |
| 900 | 500 + 100 + 100 + 100 |
| 950 | 500 + 50 + 100 + 100 + 100 |

### High range — 5 kΩ (K6) switched IN

Add **5000** to every low-range row:
5100, 5150, 5200, 5250, 5300, 5350, 5400, 5450 · *(gap 5500/5550)* ·
5600, 5650, 5700, 5750, 5800, 5850, 5900, 5950.

### Gap note — exactly 500 Ω is not reachable

500 Ω total would need base 100 + 400, but one 100 Ω is tied up as the base, so
the switchable set maxes at 50 + 3×100 = 350 before the 500 Ω resistor jumps to
600. Nearest hits: **450** and **600**. Options if a service manual demands
exactly 500 Ω: (a) accept 450/600 within tolerance; (b) **add one 150 Ω or
200 Ω** 300 W non-inductive resistor to fill the gap; (c) NOT recommended — using
the 50 Ω as base frees all four 100s (→ 400 → 500 total) but then every load ends
in "50" and you lose the round hundreds like 300. Confirm OEM loads first.

---

## BOM — switching

| Qty | Ref | Part | Spec | Source | ~$ ea |
|-----|-----|------|------|--------|-------|
| 5 | K1–K5 | **Omron G2RL-1A-E-DC12** | SPST-NO power relay, 16 A, 1000 Vrms open-contact, 5 kV coil↔contact, 12 V coil (33 mA) | DigiKey / Mouser | 3 |
| 1 | K6 | **Standex-Meder HM12-1A69-20-6** | SPST-NO HV reed relay, 3 A, **10 kV** switching / 15 kV breakdown, 12 V coil (~80 mA) | Newark / Mouser | 35 |
| 6 | S1–S6 | **SPST panel toggle** | any std mini toggle, ≥12 VDC / 1 A (switches coil current only) | DigiKey / any | 2 |
| 6 | D1–D6 | **1N4001 diode** | flyback across each coil (band→+12 V) | DigiKey | 0.10 |
| 1 | PS1 | **12 VDC 1 A supply** | wall adapter / DIN — powers coils | any | 8 |
| 1 | — | terminal strip / barrier block | 7 nodes, main chain wiring | any | 5 |

Recommended spares (reliability): +2× G2RL, +1× HM12, +2× toggle.

## BOM — resistors (ON HAND — verify non-inductive before use)

| Qty | Value | Rating | Role / chain position |
|-----|-------|--------|------|
| 1 | 5 kΩ | 300 W+, non-inductive | K6 — active end |
| 1 | 500 Ω | 300 W+, non-inductive | K5 |
| 3 | 100 Ω | 300 W+, non-inductive | K2, K3, K4 |
| 1 | 50 Ω | 300 W+, non-inductive | K1 — return end |
| 1 | 100 Ω | 300 W+, non-inductive | base (hardwired) |

**Non-inductive is mandatory** — wirewound is inductive and makes the load look
reactive at ESU frequencies (350 kHz–4 MHz), corrupting every V/I reading.

## BOM — enclosure / safety

| Qty | Part | Note |
|-----|------|------|
| 1 | Fully enclosed insulated case | no exposed metal on HV side |
| 1 | Heatsink + fan for resistors | 300 W ≈ a soldering iron — short bursts only |
| — | HV silicone wire (15–20 kV) | active end / anything near the 5k |
| 2 | 5 kV binding posts (Pomona/Keystone) | ESU active + return input |
| — | Ferrite bead on coil harness | where it exits the HV compartment (ESU EMI) |
| 6 | 100 nF cap across each coil | EMI / contact snubbing |

Keep exposed HV nodes **12–15 mm** apart (≈1 mm/kV + margin). Insulated case,
**no earth bond on the load side** — ESU output is isolated; keep it that way,
it's also what bounds common-mode stress on the relay coil↔contact insulation.

---

## Notes / ceilings

- **K5 (500 Ω) coag-peak ceiling.** At 300 W into 500 Ω, high-crest-factor
  coag/fulgurate peaks (CF 6–9) can exceed the G2RL's 1414 V peak standoff. Two
  options: (a) treat K5 as **cut/blend only**, run coag verification on the 5 kΩ
  (K6) tap; or (b) **upgrade K5 to a second HM12-1A69-20-6** (+$35). Default is
  (a). K1–K4 never see coag peaks — cut mode is low crest factor and they sit at
  the low-voltage end of the chain.
- **Cold-switch only.** Every relay/switching-voltage rating above is contact
  standoff, not arc interruption. Nothing switches live RF.
- **Rotary switch not needed.** The 5 kΩ is on the HM12. If you already have the
  ceramic rotary and prefer a knob for the 5 kΩ, it's a valid substitute for K6
  (it self-heals from flashover; a reed relay doesn't). Either/or, not both.
- **Cheap + higher voltage?** Reed relays are the cheap path to HV standoff
  (small contacts, big gap). Power relays (G2RL etc.) cap ~1 kV across contacts
  by package physics — can't buy that up cheaply. The cheaper move is the chain
  ordering above, which removes the *need* for HV on the low-ohm relays.
- **µC upgrade path:** drop in an 8-ch ULN2803A screw-terminal driver module
  (~$6, built-in flyback → D1–D6 optional) + a Pi Pico / Arduino. Toggles → µC
  outputs. No change to the relay/resistor side. Firmware must hard-interlock:
  never move a relay while RF is keyed.
- **Bench check before use:** DMM every toggle combination against its label.
  Verify actual = labeled. Do once, tape the table inside the lid. Catch a
  miswire with a meter, not with 300 W.
