# EG4 Solar Report for Home Assistant

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=papac0rn&repository=ha-eg4-solar-report&category=integration)
[![Open your Home Assistant instance and start setting up EG4 Solar Report.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=eg4_solar_report)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-papac0rn-orange?logo=buy-me-a-coffee)](https://buymeacoffee.com/papac0rn)

**Is my solar system healthy?** This integration answers that in plain English.

It reads your EG4 inverter's own log, either from the **EG4 Monitor Center** (the same data you can export from the
website) or from the history already in your Home Assistant. It runs **22 checks** on it, and tells you **Healthy**, **Watch** or **Act**, with what it found and what to do
about it. It works on today or on the last 7 days, runs on a schedule if you want, and can run itself after a power outage.

> **This is a test version (0.3.0-beta.6)** that adds parallel inverters, the 12000XP and FlexBOSS 18, setup without an
> EG4 login, and time-of-use electricity rates. It was built from real FlexBOSS 21 logs. Parallel systems, the FlexBOSS 18 and the 12000XP have only been tried
> with made-up data, so compare the numbers with EG4's app. Please [open an issue](https://github.com/papac0rn/ha-eg4-solar-report/issues) if something looks wrong.

![The Solar Report page: verdict, readouts, alarm and temperature panels, findings](images/report-top.png)

<details><summary>The charts</summary>

![Harvest, energy, PV vs AC, line voltage, state of charge, cell voltage and temperature charts](images/report-charts.png)
</details>

## What it tells you

A real example, from a 4-day stretch where one battery pack had dropped offline:

> **ACT.** Needs attention this stretch. 494 kWh harvested, 95.6 % self-supplied, zero faults.
>
> - 🔴 **Battery pack offline: 3 of 4 packs.** The discharge limit read 600 A instead of 800 A until 12:49 on Aug 26,
>   when the missing pack rejoined.
> - 🟡 **Grid voltage within 3.1 V of the inverter trip.** It peaked at 260.9 V while exporting 14 kW; the inverter
>   disconnects at 264 V.
> - 🟡 **16 kW AC clipping.** The inverter sat at its output ceiling on sunny afternoons.

Every report also has a stat grid (harvest per MPPT, house load, export, import, self-sufficiency, value, battery SOC against its floor, backup hours, battery cycles, round trip, grid volts, heatsink),
an alarm panel, a temperature panel, a day-by-day table, seven charts, and a numbered "What to do" list at the top.

It also **remembers warnings from earlier reports**. A warning that clears by itself in four minutes looks harmless, but
if it comes up on three days in a month, the report says so and lists the dates.

## Install (about 10 minutes)

**You need:** Home Assistant 2025.7 or newer with [HACS](https://hacs.xyz/docs/use/download/download/) installed, and the email and
password you use for the [EG4 Monitor Center](https://monitor.eg4electronics.com) website.

1. **Add it to HACS.** Click the **Open your Home Assistant instance** button at the top of this page, then **Add**.
   <br>(Or in HACS: ⋮ menu → **Custom repositories** → paste `https://github.com/papac0rn/ha-eg4-solar-report`,
   type **Integration** → **Add**.)
2. **Download it.** In HACS, open **EG4 Solar Report** → **Download** → **Download**.
3. **Restart Home Assistant.** Settings → ⋮ (top right) → **Restart Home Assistant**.
4. **Set it up.** Click the **start setting up** button at the top of this page.
   <br>(Or Settings → Devices & services → **+ Add integration** → search **EG4 Solar Report**.)
5. **Sign in** with your EG4 Monitor Center email and password, then click through the screens. Most answers are
   filled in for you. See the [Setup Guide](https://github.com/papac0rn/ha-eg4-solar-report/wiki/Setup-Guide) for
   what each one means.
6. **Pick where the report goes.** The last screen asks: a new **Solar Report** dashboard in the sidebar, or a tab on a
   dashboard you already have. A notification tells you where it went.
7. **Run your first report.** On that page, press **Generate Report**. It takes about half a minute.

Step-by-step pictures and answers to common problems are in the **[wiki](https://github.com/papac0rn/ha-eg4-solar-report/wiki)**.

## Already have the EG4 Web Monitor integration?

Good: keep it. The two work together. This one reads your battery size, pack count and SOC floor straight from that
integration's sensors, and both use the same `pylxpweb` library at compatible versions.

### Setup without an EG4 login

If EG4 Web Monitor is installed, setup offers **Use EG4 Web Monitor (no EG4 login)**. It finds your inverters there and the
report is built from your Home Assistant history. The inverter's own grid trip limits can't be read this way, so the report
uses 264 V unless you set another value.

## Parallel inverters

Leave every inverter ticked during setup. The report adds them up for solar, house load, grid, battery and savings, then
checks each inverter by itself, so a problem says which one has it. If they share one battery bank, say so when asked:
the bank is then counted once.

- Setup asks for the names and current limits of the solar inputs on each inverter, and for its battery packs if every
  inverter has its own bank. You can change them later under **Configure**.
- If two strings share an input, name it for both, such as "East + West", and enter how many strings it has. The inverter
  measures an input as a whole, so the report can't show the strings separately.
- If one inverter has no data for a day, the report says so, because that day's totals are too low.
- With a GridBOSS, compare import and house load with EG4's app. That combination hasn't been checked.

## Time-of-use rates

If your electricity costs less at night or more in the evening, turn on **My price changes with the time of day** during
setup, or later under **Configure → Electricity prices**. Then add the rates from your utility's plan:

- Each rate has a name, a price and hours, and can be limited to weekdays, weekends or certain months. Hours you don't add
  cost your normal import rate.
- Example: an import rate of $0.30, plus a rate called Off-peak at $0.08 from 11 PM until 7 AM.
- A rate with two blocks of hours goes in twice. Where two rates overlap, the one higher in the list counts.
- Pick the holidays your utility treats as a weekend, if it has any.
- If exports earn a different amount at some hours, enter that with the rate. For net metering at the full price, enter the
  same price for both.
- The last page shows the whole plan in words, so you can compare it with your utility's page before saving.

The report then has an **Electricity by rate** table: what the house used, what you bought, what it cost and what exports
earned at each rate. **Value** compares the bill with what the same house load would have cost without the system, hour by
hour. Charging the battery from the grid at night and using it in the evening therefore counts as savings. A report that ends while
that power is still in the battery can show a value below zero.

Good to know:

- Seasons go by whole months. Fixed, demand and usage-tier charges aren't included, and exports are valued as they happen,
  so a bill that nets a whole month can differ.
- A new price also applies to older days if you run the report for them again.
- The hours come from the clock in your data: your inverter's own clock with the EG4 log, or Home Assistant's with its history.
  Check that the inverter's clock is right.
- If nothing was logged for a while, that energy is shared out evenly over the gap, and the report says how much.

## Off-grid mode

Any EG4 inverter can run off grid, in an outage or because you set it that way. The house then runs from the backup output,
and the report counts that as house load.

- If the grid voltage is gone, it's reported as an outage. If the voltage is there and the inverter runs off grid for more
  than 15 minutes, it's treated as your choice.
- With no grid power in the whole period, the report says so once and skips the other grid checks.
- The **12000XP and 6000XP** always run the house this way, so pick your model during setup. Their house load is worked out
  from solar, battery and grid, and includes the few percent the inverter itself uses.

## How often it contacts EG4

EG4 hasn't published a request limit, but some owners report being locked out for a day after software asked too often.
So this integration asks for very little:

- **It never polls in the background.** It only contacts EG4 when a report runs: when you press Generate, once a week, or
  after an outage, if you turned those on.
- **One download per inverter for each report**, plus a sign-in when needed. If EG4 Web Monitor isn't installed, one more request reads your
  battery limits. The inverter's grid limits are read about once a month (three requests).
- **Pressing Generate again** while a report is being built does nothing, and the same report within 5 minutes reuses the
  log it already has.
- **If EG4 refuses a request, it waits**: 5 minutes, then 30 minutes, then 2 hours if it keeps refusing. Restarting Home
  Assistant doesn't skip the wait.

### No requests at all: use your Home Assistant history

If you have [EG4 Web Monitor](https://github.com/joyfulhouse/eg4_web_monitor), open **Configure → Data source** and pick
**Home Assistant history**. The report is then built from the sensor history you already have and asks EG4 for nothing.
EG4 Web Monitor keeps its own connection to EG4, so its polling settings still matter.

Good to know:

- It goes back only as far as Home Assistant keeps history (10 days unless you changed it).
- Energy per array is worked out from each array's power, then matched to the inverter's own daily total.
- It can catch short warnings the EG4 log misses, but counts each one as a full 5-minute sample.
- Battery cell spread is the widest one inside a single pack, so it can read lower than the EG4 log.
- The energy counter cross-check shows "No data", because those counters aren't in the sensors.
- The grid trip voltage is the last one read from your inverter, or 264 V if it was never read. You can set it yourself.
- Over a week on a FlexBOSS 21, solar matched the EG4 log within 0.1 kWh a day per array. If a key sensor is missing on
  your model, the report stops and names it. Please open an issue if that happens.

## The 22 checks

Each check is rated **OK**, **Info** (worth knowing), **Watch** (keep an eye on it) or **Act** (needs attention).

| Group | Checks |
|---|---|
| Grid | Outages and blips · Transient-failure signature (W016–W018) · High grid voltage · Low grid voltage · Grid frequency |
| Battery | Pack-dropout signature (W004 + W027) · All packs online · Cell balance · Cell voltage limits · Cell temperature · State of health · Grid carrying load while the battery sits out |
| Inverter | Fault codes · Warning codes · Heatsink temperature · Output ceiling · MPPT current · PV string voltage |
| Arrays | Array balance (each array against its own usual output in clear sun) · Open string |
| Data | Logger gaps · Energy counter cross-check |

Fault and warning codes are decoded into plain language and judged **one-off** (cleared on its own, often during a grid
blip) or **repeating**, within the report and over the last 30 days. Codes it doesn't know are flagged Watch, never ignored. Details are on the
[Checks Explained](https://github.com/papac0rn/ha-eg4-solar-report/wiki/Checks-Explained) wiki page.

The report only sees what the inverter logs. Limits such as the 264 V trip point are typical values; check them
against your own inverter settings.

## For dashboard builders and automations

- `sensor.<station>_report`: state is `healthy`, `watch`, `act` or `error`. Its attributes hold the whole report:
  `summary`, `chips`, `stats`, `rates`, `mppt`, `alarms`, `temperatures`, `daily`, `totals`, `findings`, `checks`, `codes`,
  `actions`.
- `binary_sensor.<station>_action_needed`: on for Act or a failed run.
- `select.<station>_report_period`, `date.<station>_report_end_date`, `button.<station>_generate_report`,
  `sensor.<station>_last_generated`.
- Seven chart images, `image.<station>_chart_harvest`, `_energy`, `_pv_ac`, `_grid_voltage`, `_soc`, `_cell_voltage` and
  `_temperatures`, redrawn every run. Show them with the built-in **Picture entity** card.
- Service `eg4_solar_report.generate` (optional `period`, `end_date`).
- Event `eg4_solar_report_generated` with `verdict`, `range`, `counts` and `new_findings`.

See the [Dashboard Guide](https://github.com/papac0rn/ha-eg4-solar-report/wiki/Dashboard-Guide) for examples.

## Privacy and disclaimer

- Your EG4 login is stored only in your Home Assistant, like any other integration's login. Reports stay in your
  Home Assistant. **Download diagnostics** hides your login, station and serial numbers.
- This uses **unofficial** access to the EG4 Monitor Center. It is not affiliated with or endorsed by EG4 Electronics,
  and it may break if EG4 changes their website.

## Credits

- [pylxpweb](https://github.com/joyfulhouse/pylxpweb) by joyfulhouse, for the Monitor Center client, the export
  parser and the fault and warning code names
- [EG4 Web Monitor](https://github.com/joyfulhouse/eg4_web_monitor) by joyfulhouse. When it's installed, this report reads
  your battery size, pack count and SOC floor from its sensors. If you use EG4 with
  Home Assistant, you probably want it too.
- Built with [Claude Code](https://claude.com/claude-code)

## Support

If the report saves you a headache, you can [buy me a coffee](https://buymeacoffee.com/papac0rn).

## License

MIT
