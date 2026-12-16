# bin/

Scripts installed to `/usr/bin` (`install.sh` copies each `bin/x.py` as `x`).
`ui.py` and `cli.py` are the exceptions: they are libraries, copied with their `.py` (`/usr/bin/ui.py`, `/usr/bin/cli.py`). `.md` files are not installed.

| Command | What it does |
|---|---|
| `dtop` | system monitor: cpu, gpu, mem, disks, net, processes (+ a `stats` window with clock, volume and temperatures) |
| `deditor` | modal editor modeled on my Neovim setup |
| `dmenu` | app launcher |
| `dranger` | 3-column file browser |
| `dbar` | status bar (clock, volume, temperatures) |
| `dpackage`, `ddrive`, `dtrash` | command-line utilities, no screen |

## Golden rule

**Everything that draws to the screen goes through `ui.py`.** No script imports `curses` directly
or writes ANSI escapes. If a component is missing, it goes into `ui.py` so every program gets it.

```python
import ui

def main(c):                      # c is a ui.Canvas
    while True:
        c.clear()
        h, w = c.size()
        c.box(0, 0, h, w, "title", right="right side")
        c.gauge(1, 2, w - 4, "CPU", 42, "48°C")
        c.refresh()
        if c.key() in ("q", "esc"):
            return

ui.run(main)                      # raw=True for editors, tty=True if stdout is captured
```

## What `ui.py` provides

| Component | Use |
|---|---|
| `ui.run(main, raw, tty)` | starts curses, colors and keys; calls `main(canvas)` |
| `Canvas.put / fill / clear / refresh / size / cursor` | clipped drawing (never overflows the screen) |
| `Canvas.key(timeout)` | normalized key: `"a"`, `"up"`, `"enter"`, `"esc"`, `"ctrl-r"`, `"ctrl-right"`, ... `None` on timeout |
| `Canvas.box` | box with a title, right-hand text and footer |
| `Canvas.bar / gauge` | gradient bar / `RAM ████░░ 35% 5.5GiB` line |
| `Canvas.header` | three-zone status line (left, center, right) |
| `Canvas.toast / status / suspend` | temporary message / last row / drop to the shell and come back |
| `ListView` | scrollable list with a cursor (`draw`, `handle`) |
| `Input`, `prompt`, `confirm` | one-line text, `:`/`/` on the last row, yes/no |
| `pick` | modal picker with search (fuzzy or filter): the editor's finder, dmenu |
| `Navigator` | the **single** navigation key table (below) |
| `style`, `usage_color`, `temp_color`, `human`, `spark`, `clip`, `fuzzy` | colors and formatting |

## Standard flags (`cli.py`)

Every tool gets its flags from `cli.py`, never from its own `argparse` setup, so a flag always means the same thing.

```python
import cli

args = cli.parse("What it does.", "input", "dry-run", "verbose", many=("input",))
```

| Flag | Meaning |
|---|---|
| `-i` `--input` | input file or folder (`many=` lets it repeat) |
| `-o` `--output` | output file or folder |
| `-c` `--config` | config file |
| `-v` `--verbose` / `-q` `--quiet` | more / only errors (exclusive) |
| `-n` `--dry-run` | show, change nothing |
| `-f` `--force` | overwrite, skip confirmations |
| `-y` `--yes` | answer yes |
| `-j` `--json` | machine readable output |
| `-C` `--compare` | compare against a list |

Custom flags go through `Parser.add` and cannot reuse a standard short flag. Output helpers: `cli.info`, `cli.debug`, `cli.warn`, `cli.die`, `cli.show`.

## Standard keys (defined in `ui.NAV`)

| Action | Keys |
|---|---|
| up / down / left / right | `i` `k` `j` `l` or arrow keys |
| page | `PgUp` / `PgDn` |
| start / end (of line or list) | `Home` `0` / `End` `$` |
| top / bottom of content | `gg` / `G` |
| next / previous word | `w` / `b` |
| next / previous tab (buffer) | `Ctrl-→` / `Ctrl-←` |
| confirm / cancel | `Enter` / `Esc` |
| quit | `q` |
| filter / search | `/` |

While a text field is active (`pick` search, `Input`), letters type: only the arrows, `PgUp/PgDn`
and `Home/End` navigate. Everywhere else, the table above applies to **every** program.

## TODO

- [ ] **Standardize action keys** (today only navigation is shared):
  - quit is `q` everywhere; `Esc` only cancels/goes back;
  - `t` terminate and `x` kill (dtop): define the equivalent in dranger (delete?) and deditor;
  - mark/select is always `Space` where it makes sense (dranger); in deditor `Space` is insert/leader;
  - sort, filter and reverse use the same letters in every list (`/`, `r`, `s`?).
- [ ] Move what is still `deditor`-specific into `ui.py`: wrapped scrolling with `scrolloff`
      (becomes a `TextView` component also usable for the `dranger` preview).
- [ ] Apply `Navigator` to all of the `deditor` content (today it only uses `Navigator.lookup`
      for cursor movement; operators like `dw`, `d$` and counts like `3j` do not exist yet).
- [ ] Configurable keys: read `NAV` from a file (`~/.config/dtools/keys`) instead of hardcoding it.
- [ ] `deditor`: LSP (diagnostics, hover, definition), splits, visual mode.
- [ ] `dtop`: AMD/Intel GPU support (today NVIDIA only, via `nvidia-smi`).
- [ ] Decide what to do with `dbar` now that `dtop` shows the same status line.
