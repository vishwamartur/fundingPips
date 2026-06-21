# FundingPips Guard

An execution gate and emergency monitor for an MT5 evaluation account. It is deliberately not a strategy and it does not claim a pass probability. Its job is narrower and more valuable: refuse orders that exceed a configured risk envelope, keep a durable opening-baseline ledger, and provide an explicit emergency flatten path.

## What is configured

The supplied configuration models the current 2 Step Pro $5K evaluation. Confirm this against the dashboard before each purchase; product rules can change.

| Control | Firm rule | Guard working rule |
| --- | ---: | ---: |
| Phase target | 6% | Target status is reported from closed balance only |
| Static max loss | 6% of starting size | Emergency reserve of 0.25% above the floor |
| Daily loss | 3% of higher opening balance/equity | Stop entries at 1.5%; emergency reserve of 0.25% |
| Per-trade risk | Evaluation has no published per-trade cap | 0.50%, reduced to 0.25% after 3% loss from start |
| Open stop-risk | — | 1.0% total, including the proposed order |
| Trade count | — | 2 admitted trades / platform day |
| R:R | — | Minimum 1:2.5 |

The live FundingPips page says the platform day resets at 00:00 UTC+3, daily loss is based on the higher opening balance/equity, and the max-loss floor is static. It also currently lists evaluation leverage as Forex 1:100, Metals 1:30, Indices 1:20, and Crypto 1:2. The default configuration therefore starts with EURUSD, GBPUSD, and XAUUSD; it excludes crypto.

Sources: [FundingPips 2 Step Pro rules](https://help.fundingpips.com/hc/en-us/articles/34502027344017-2-Step-Pro-Model), [MT5 Python integration](https://www.mql5.com/en/docs/python_metatrader5).

## Design that matters

```mermaid
flowchart LR
  S[Strategy signal] --> P[Live-price preflight]
  P -->|reject| J[SQLite event ledger + alert]
  P -->|approved| K{Two live keys?}
  K -->|no| D[Dry-run result]
  K -->|yes| M[MT5 order_send]
  W[5-second MT5 monitor] --> H{Hard floor / buffer?}
  H -->|no| J
  H -->|yes and --live| F[Flatten all positions]
```

- Stop-loss cash risk is calculated through MT5's `order_calc_profit`, so it uses the broker's symbol contract and account currency rather than a generic pip-value table.
- The daily opening baseline is never guessed. Until its verified higher opening balance/equity is recorded, every entry is blocked. This is intentional.
- Live orders require both `execution.enabled = true` in TOML and `--live` on the command line. The default is safe dry-run.
- The risk gate protects only orders routed through `fp-guard`. Keep manual trading and other EAs off this account. The monitor can react to unmanaged exposure, but no external watcher can guarantee prevention before a fast market moves.
- A gap, rejection, disconnect, or slippage can still breach a prop-firm limit. Use the internal buffer; never treat software as a guarantee.

## Install on the Windows MT5 VPS

Use Python 3.11+ on the same Windows machine that runs the desktop MT5 terminal. Leave the terminal logged in, or set `MT5_LOGIN`, `MT5_PASSWORD`, and `MT5_SERVER` as environment variables. Do not put credentials in the TOML file.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e .[dev]
copy config\challenge.toml config\live.toml
fp-guard --config config\live.toml doctor
```

Keep `execution.enabled = false` through the complete demo run. For Telegram alerts, set `telegram_enabled = true` and provide `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` as VPS environment variables.

The VPS helper scripts are [windows/install.ps1](/Users/vishwa/Desktop/funding/windows/install.ps1) and [windows/run-monitor.ps1](/Users/vishwa/Desktop/funding/windows/run-monitor.ps1). Configure Task Scheduler to run the monitor script at VPS boot **only after** the demo burn-in; set “restart on failure” as a second safeguard.

## Daily operating runbook

1. At the FundingPips platform reset, read the dashboard's opening balance and opening equity. Record both; the guard stores the higher as the day’s firm baseline.

   ```powershell
   fp-guard --config config\live.toml record-opening --opening-balance 5000 --opening-equity 5000
   ```

2. Inspect health before trading. A missing baseline, wrong currency, or soft stop is an intentional no-trade state.

   ```powershell
   fp-guard --config config\live.toml status
   ```

3. Ask the gate for a safe maximum lot size. `sl` and `tp` are absolute MT5 prices, not pips.

   ```powershell
   fp-guard --config config\live.toml size --symbol EURUSD --side BUY --sl 1.08400 --tp 1.10650
   ```

4. Preflight the exact signal. This does not send an order.

   ```powershell
   fp-guard --config config\live.toml preflight --symbol EURUSD --side BUY --volume 0.04 --sl 1.08400 --tp 1.10650
   ```

5. Only after 20+ demo sessions with journal review, change `execution.enabled` to `true`. The second key remains required.

   ```powershell
   fp-guard --config config\live.toml trade --live --symbol EURUSD --side BUY --volume 0.04 --sl 1.08400 --tp 1.10650
   ```

6. Run the emergency monitor as a persistent task. Without `--live` it only alerts. With `--live`, it may close all positions if the guard enters an emergency state; it never opens trades.

   ```powershell
   fp-guard --config config\live.toml monitor --live --interval 5
   ```

Do not use `record-opening --replace` casually. It is only for correcting a value after comparing it to the firm dashboard.

Your algo should route a validated signal through `GuardService.submit`, as sketched in [examples/strategy_gateway.py](/Users/vishwa/Desktop/funding/examples/strategy_gateway.py). `live=False` is the default in the example; it is meant to be wired into your signal stack during the demo phase first.

## Challenge plan

**Gate 0 — validate the edge.** Freeze one strategy, a small allowed-symbol set, entry/exit rules, news behavior, and the maximum setup frequency. Backtest with costs and run at least 20 demo trading sessions using the same MT5 feed and exact guard settings. Record expectancy, max losing streak, fill/slippage, and rule-compliance rate. A positive backtest is not enough if the live execution path differs.

**Phase 1 — earn deliberately.** Start at 0.5% stop-risk only while above the 3% loss-from-start reduction point. The guard will deny low-R:R entries, duplicate-symbol stacking, a third trade, and any order that would consume the daily/static buffer. Aim to finish with closed trades; the published rules say floating profit alone does not pass the phase.

**Phase 2 — preserve.** Set `normal_risk_per_trade = 0.0025` before beginning Phase 2. Copy the strategy parameters; do not try to “upgrade” a working model under evaluation pressure. Update `account.phase = "phase_2"` and use a new state file for the new MT5 login (for example `--state data/phase-2.sqlite3`), while retaining the Phase 1 database as the journal.

**Master account — re-audit.** The published master-account rules include different leverage, risk-per-trade-idea controls, news windows, and a temporary weekend-hold restriction. Treat it as a separate configuration and re-confirm the policy before enabling it.

## Test the policy

```powershell
pytest
```

The test suite verifies baseline handling, daily loss using the higher opening value, static-floor equality, the soft stop, 0.5% risk enforcement, reduction at 3% loss, and unstopped-position blocking. It deliberately does not send any MT5 order.
