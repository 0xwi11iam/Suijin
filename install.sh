#!/usr/bin/env bash
#
# Suijin installer — macOS / Linux native
#
#   curl -fsSL https://raw.githubusercontent.com/0xwi11iam/Suijin/main/install.sh | bash
#
# Interactive start (when run in a terminal): confirms your OS and pip
# command with detected defaults — just press Enter. Piped/non-interactive
# runs skip the questions and use auto-detection.
#
# Dependencies are resolved FULLY: missing git/python3 (and venv/build
# headers on apt systems) are installed automatically; nothing is left
# for the user to fix by hand.
#
# Tiers:
#   (default)  python core        — fastest: agent + 50+ pure-python tools
#   --tools    + common pentest   — nmap, gobuster, ffuf, sqlmap, ...
#   --full     + heavy arsenal    — metasploit, impacket, hashcat, ...
#
# Windows? NOT SUPPORTED. macOS/Linux only; a Windows host runs Suijin
# only inside the Box (suijin box build,
# a sealed Linux container; see README "The Box").
# Existing Kali container? Use kali-setup.sh instead.
#
# Flags:  --tools | --full | --no-tools | --dev[=PATH] | -h/--help
#         --dev installs from the local source tree the script lives in
#         (or PATH when given) — live symlink, edits are picked up. Run
#         interactively from inside a checkout and dev is the DEFAULT.
# Env:    SUIJIN_INSTALL_DIR (default ~/.suijin), SUIJIN_BIN_DIR
#         (default ~/.local/bin), SUIJIN_REPO (default GitHub; may be local),
#         SUIJIN_NO_PATH_EDIT=1 skips shell rc edits
#
set -euo pipefail

REPO_URL="${SUIJIN_REPO:-${MEDUSA_REPO:-https://github.com/0xwi11iam/Suijin.git}}"
INSTALL_DIR="${SUIJIN_INSTALL_DIR:-${MEDUSA_INSTALL_DIR:-$HOME/.suijin}}"
BIN_DIR="${SUIJIN_BIN_DIR:-${MEDUSA_BIN_DIR:-$HOME/.local/bin}}"
export SUIJIN_NO_PATH_EDIT="${SUIJIN_NO_PATH_EDIT:-${MEDUSA_NO_PATH_EDIT:-0}}"

TIER="core"
DEV_FLAG_SOURCE=""   # set when --dev[=PATH] passed
for arg in "$@"; do
  case "$arg" in
    --tools) TIER="tools" ;;
    --full)  TIER="full" ;;
    --no-tools) TIER="core" ;;
    --dev) DEV_FLAG_SOURCE="auto" ;;
    --dev=*) DEV_FLAG_SOURCE="${arg#--dev=}" ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) printf '[suijin] unknown flag: %s (see --help)\n' "$arg"; exit 1 ;;
  esac
done

# Running from inside a checkout? (script dir has pyproject.toml + suijin/)
# Then dev mode — installing from THIS local copy — becomes the default,
# and the source path defaults to the script's dir (not $PWD).
#
# BASH_SOURCE[0] is UNSET when this script is run the way its own header
# documents: `curl -fsSL … | bash`. Under `set -u` that is a hard
# "BASH_SOURCE[0]: unbound variable" on the documented install path.
# $0 is the correct fallback there (and equals the script path when it is
# run as a file).
_SELF="${BASH_SOURCE[0]:-$0}"
SCRIPT_DIR="$(cd -- "$(dirname -- "$_SELF")" 2>/dev/null && pwd -P)" || SCRIPT_DIR="$PWD"
RUNS_FROM_CHECKOUT=0
if [ -f "$SCRIPT_DIR/pyproject.toml" ] && [ -d "$SCRIPT_DIR/suijin" ]; then
  RUNS_FROM_CHECKOUT=1
fi

# ── output helpers ─────────────────────────────────────────────────────
# One visual language for the whole wizard: a cyan spine, dim details, and
# a status word on every line so a long install is readable at a glance.
BOLD=""; CYAN=""; BLUE=""; GREEN=""; YELLOW=""; RED=""; DIM=""; OFF=""; WHITE=""; SPIN=0
FRAMES=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏)
ROW_W=56   # the spinner column: every row's text is padded to here
if [ -t 1 ]; then
  BOLD="\033[1m"; CYAN="\033[36m"; BLUE="\033[38;5;75m"; GREEN="\033[32m"
  YELLOW="\033[33m"; RED="\033[31m"; DIM="\033[2m"; OFF="\033[0m"; WHITE="\033[97m"; SPIN=1
fi
STEP=0; TOTAL=8; T_START=$(date +%s)
LAST_CLASS=ok   # set by spin_row; read by callers (set -u safe from the first line)

# The step rail: ── 3/8 · creating virtualenv  ───────────── (dimmed tail)
step() {
  STEP=$((STEP+1))
  local head=" ${STEP}/${TOTAL} · $* "
  local line; line=$(printf '%s' "$head" | wc -c | tr -d ' ')
  local fill=$(( 62 - line )); [ "$fill" -lt 4 ] && fill=4
  printf "\n${CYAN}──${BOLD}%s${OFF}${CYAN}%s${OFF}\n" "$head" "$(printf '─%.0s' $(seq 1 $fill))"
  _s=$(date +%s)
}

# row_text LABEL PCT → the line padded so the right column starts at ROW_W.
# The percentage is always one decimal, growing as the work progresses.
row_text() {
  local label="$1" pct="$2"
  printf "%-${ROW_W}s %5.1f%%" "$label" "$pct"
}

# spin_row LABEL COMMAND...
# Runs COMMAND while a right-aligned spinner animates beside a percentage that
# counts up smoothly toward 99.9 (the last tenth lands with the result). The
# row ends:
#   ✔  green  the command succeeded
#   ▲  yellow it exited non-zero but the work mostly happened (a warning, a
#             skipped optional piece) - non-breaking, reported not hidden
#   ✖  red    the command failed and its error is the last two lines
# A command that prints WARN: lines is treated as the yellow case even on exit 0.
spin_row() {
  local label="$1"; shift
  local out start i=0 pid rc pct pct_delta
  if [ "$SPIN" = 0 ]; then
    printf "  %-${ROW_W}s  " "$label"
    out=$("$@" 2>&1); rc=$?   # capture FIRST: $? after an if-assignment is the if's status
    # The row's class comes from rc AND the output: 0 + no WARN = ok, 0 + WARN
    # or a non-fatal rc (1) = yellow, anything worse = red. The script's overall
    # failure is decided by the caller from the CLASS, not the raw rc - a yellow
    # row is reported, never counted as a broken install.
    if [ "$rc" = 0 ] && ! printf '%s' "$out" | grep -q "WARN:"; then
      printf "${GREEN}✔${OFF}\n"; LAST_CLASS=ok
    elif [ "$rc" = 0 ] || [ "$rc" -lt 2 ]; then
      printf "${YELLOW}▲${OFF}\n"
      printf "${YELLOW}    %s${OFF}\n" "$(printf '%s' "$out" | grep "WARN:" | head -2)"
      LAST_CLASS=warn
    else
      printf "${RED}✖${OFF}\n"
      printf "${RED}    %s${OFF}\n" "$(printf '%s' "$out" | tail -2)"
      LAST_CLASS=fail
    fi
    return 0
  fi
  out=$(mktemp); start=$(date +%s%N)
  printf "\033[?25l"   # hide the cursor while animating
  ( "$@" ) >"$out" 2>&1 &
  pid=$!
  pct=0.0
  while kill -0 "$pid" 2>/dev/null; do
    # ease toward 99.9: the step shrinks as the percentage grows
    pct_delta=$(awk -v p="$pct" 'BEGIN { printf "%.1f", (99.9 - p) * 0.08 + 0.1 }')
    pct=$(awk -v p="$pct" -v d="$pct_delta" 'BEGIN { q = p + d; if (q > 99.9) q = 99.9; printf "%.1f", q }')
    printf "\r  %s  ${CYAN}%s${OFF}" "$(row_text "$label" "$pct")" "${FRAMES[$((i % ${#FRAMES[@]}))]}"
    i=$((i+1)); sleep 0.08
  done
  wait "$pid"; rc=$?
  printf "\033[?25h"
  local secs; secs=$(awk -v a="$start" -v b="$(date +%s%N)" 'BEGIN { printf "%.1f", (b - a) / 1e9 }')
  if [ "$rc" = 0 ] && ! grep -q "WARN:" "$out"; then
    printf "\r  %s  ${GREEN}✔${OFF} ${DIM}(+%ss)${OFF}\n" "$(row_text "$label" 100.0)" "$secs"; LAST_CLASS=ok
  elif [ "$rc" = 0 ] || [ "$rc" -lt 2 ]; then
    printf "\r  %s  ${YELLOW}▲${OFF} ${DIM}(+%ss)${OFF}\n" "$(row_text "$label" 100.0)" "$secs"
    printf "${YELLOW}    %s${OFF}\n" "$(grep "WARN:" "$out" | head -2)"
    LAST_CLASS=warn
  else
    printf "\r  %s  ${RED}✖${OFF} ${DIM}(+%ss)${OFF}\n" "$(row_text "$label" 100.0)" "$secs"
    printf "${RED}    %s${OFF}\n" "$(tail -2 "$out")"
    LAST_CLASS=fail
  fi
  rm -f "$out"
  return 0
}

# detect_row NAME COMMAND... → the pre-install check rows.
detect_row() {
  local name="$1"; shift
  local ver
  if ver=$("$@" 2>/dev/null); then
    printf "  ${CYAN}%-14s${OFF}%-28s${GREEN}✔${OFF}\n" "$name" "$ver"
  else
    printf "  ${CYAN}%-14s${OFF}%-28s${RED}✖ not found${OFF}\n" "$name" ""
  fi
}
ok()     { printf "  ${GREEN}✔${OFF} %s ${DIM}(+%ss)${OFF}\n" "$*" "$(( $(date +%s) - _s ))"; }
warn()   { printf "  ${YELLOW}▲${OFF} %s\n" "$*"; }
fail()   { printf "\n  ${RED}✖ %s${OFF}\n\n" "$*"; exit 1; }
note()   { printf "    ${DIM}%s${OFF}\n" "$*"; }
kv()     { printf "    ${DIM}%-12s${OFF}%s\n" "$1" "$2"; }

# ask_default PROMPT DEFAULT — sets ANSWER; non-TTY runs (curl | bash)
# take the detected default without blocking on stdin.
ask_default() {
  if [ -t 0 ] && [ -t 1 ]; then
    printf "  ${BLUE}?${OFF} %s ${DIM}[%s]${OFF} ${CYAN}›${OFF} " "$1" "$2"
    read -r ANSWER || true
    ANSWER="${ANSWER:-$2}"
  else
    ANSWER="$2"
  fi
}

# ── Sui, the mascot (the operator TUI's own dragon, frame 0) ───────────
# The art is lifted verbatim from the operator TUI so the install screen
# shows the same Sui. It is 10 lines, at most 28 visible cells wide, block
# glyphs only; the ANSI colors ride along untouched.
SUI_ART=(
'                                  OUOI            JUJ                                               '
'                                   LUSI    GTM     IUL    JH                              VU        '
'                                    HSUOJ  HTQF     MUPL GTSG                          WYX          '
'                                      ISTRIJLUPFI    JRURIITM                         XXX           '
'                                     I  ISTTRPTUJQJ IJ KSUTUTI                       XXXWW          '
'                               HKOPOPNKOKIINTUTUTTLOMJQLJHMTUUMH                      WXXXXXYYYX    '
'                        OKIJNTTSNQSUTNNRTRMNRSKPTTTTQIPSTPTPNTUTOHH                      WXXWWXV    '
'                            OTUUTROPRRRQRORTSRPQUSKRTTQQSSOKQPOOOSUTJ            KL         SWWV    '
'                   GFIRSTUUTRMTUUPTTPKPTRTTQTUNOILPQMRTUUTTUUTTTUUTUUNI J       L        SUXWWW     '
'                   NLNPPTPQUUUUUUUTTTUUSOQTTTTTMTSONMTTPSUUUOTOSSRUUUTUQKNH     O       XXWV        '
'                SMSTTTTLSUUTUUUTPRROKNTOJJTPTUTUSHTUPOOTUTUUUKRRTQLLLSUUURPL    MPL     VVWVVTT     '
'              OMK MPTOTUUUUUUUUUTTTTUTTNTTTTUTRRQRROQTUTTUUUTTNKLNNOTTMSROPF       KONO    SSTVWXWV '
'                KLTSOTUUUUUUUUTTTRRSRSSKSPSRNNPSUPSSMSUTUUUTTQLG CEKSRPRLF           PM      SWWXQ'
'               MOTROTTTUUUUUUUTSTTSUURSRMQTTTRSRSRRNSQTUUTUUTTUTRRTROSTUSUSRTQPNPONH   IN     TUVUT '
'              JUTTOTTTUUUUTTTRUUUUSF      GQTPMOSTTIORTTTSSSSTRQRUUUUUUUUUTPRMTUTUUQQLSNG  VWUVU '
'             LOIOPRTTUUUUUURUUOOMJ     NMHH  GIMTTSRPPTUUQQQSGQIKLKJKMMMQRQRPLQJKTQLOJJ   WVR       '
'           JI PLTOUTUUUUUUQQUTUH           GIQTURKKTONRTRTTUUTMNGKTNSKJF KGORRTSRQMOMK     QUWV     '
'             ROTUOUTUUUUUUSUURSN                HG  JHKOOQNMNPSUSKQKOTPTG  I JKKKHHI   RSTWVTWU    '
'             QTRQOTTUUUUUUQRUTPN     NON                 I     GPMTHHITTQG  HH        WTUVWVT     '
'             OLUORRTUUTTTUSTUUUIOO         MNL               JQMHFJUJLLQSRMK J  QQRRUWW             '
'               NRUOUUUUUUUTRTOVNOS            JNL         IPRG     GTMIOLOTNJK                          '
'               KQTPNUUUUUUURUTUUUUSRONGH            JIIII         JKOTLOMMMMPM                         '
'                OSPUNUUUUUTUUUTTQTUTUQTTUUTSTTTRGFFLM             IHINQTUUUSNG                        '
'                P NSURQUUUUUUTUTTTTTRRSRSRQTUTTSNUUUUURONI           LJOLOLGI                         '
'                   NQTQRQUUUTTUUTUUTTTUTUTTTTSQUUUUUUSUUUUQL                                        '
'                     OMQUUPQTTUUUUUUUUUUUUUUUUUUUUTSRTUTUTUUPTNP                                    '
'                        NSPLUTOKSUUTTTTUUUUUUUUUUUUUUUSTTTORTUUUMR                                 '
'                JLPL  J    J KMTPNSSQONPPORUTUUUUUUUUUUTUUUUUUUTROO                                 '
'          MLNUTRNPLUUNUSRKJI    KLMKLKLQUMMJRSOMTUUUTTUUUUSTUTTSUUTM                                '
'       RPPSTQQPSTUUUTTPORTQSOM K         NK  LNRNSQUUTTUUUUQTUTTUUTSO                              '
'       KTNRUUUUUUUTTTTTUUUTOTSP OI             L GURTTTTUUUUSUUTTUTTNN                              '
'     HOORUUUUUUTTTTTTUTTUTTUTQQRRRMNH           JIRPPTTTTUUUTSOPPSRUTP             JTUOMMN          '
'     UMTTUUTTTTTTTTTTTIRTUTUTTTTNTTPPPM M   L    RTTMTTTTUUTTTUTTTUUTQ           OUTNSPTUPN         '
'    TNTTTUUUUTRSSUTSRTNRNSMSUUTTTTQQOURP RNL LQRQTQTQTUUTUUUTRUTUUUUNP          HRTOPTI K GH       '
'    PTUTUUUTSTPTNLNMLQMQQRSQNTTTUUPQRPPOTSUUTSRTTSOSTTUUUUUURTTTSTSTUNF         FTSNROSTTSN       '
'   RSUUTTTTRQTI      IOQSRTSTRQRTUTUUTTTUUTSRSSTUUUUUTUTTUTTQTTUUUTUKULD       HPTRUUSJGIJNH      '
'   RWVUUUUSUUI       ISUOTUUUUUUUUTTUUTTUTTTUTTUUUUUUTTTTTTQRSTUTUUNRUUG     NPUUUTTI     G       '
'    YWVVVUSUUJ        IRQUUUSUTUUUUUTUUTTRTPTUUUTTTTUOOUUTUURTUTUTSRRQUUUKMNPSUUTRTTPI             '
'    ZXWWVVUUUK          OTUUTPJLKMMNSTUSKTKQUUUUTTUTUUUTQTUTUUUTTLMUUUURTUTURI EQUN                 '
'     YYYYXWUVWM          OTUUTF PKRUTRQRTUUTUUUUUUUUTUUTRSUUUTRRSSKE JROSSTTSN   FRUO               '
'         YXXYWWR          IRUUP    MNNSSSTTSQQQQQQTTUNTUUUUUSJG IGFOPOSOMI     JLL                 '
'                       HLK HRUUI       STMNPOSTUSTUUUTPOQKFF    LJNJIIJI         HG                 '
'                     KUTTURMQUUURNIINOQSK   VUTTRQNKN                                               '
'                     H    LQTUUUQRSQPRPUUP                                                          '
'                             JOVUTNLOURFHSG                                                         '
'                                JUM GRNN H                                                          '
'                                HNM  IQ                                                             '
)
WORDMARK=(
' ____        _  _ _       '
'/ ___| _   _(_)(_|_)_ __  '
'\___ \| | | | || | | '\''_ \ '
' ___) | |_| | || | | | | |'
'|____/ \__,_|_|/ |_|_| |_|'
)

# The art is the product's own boot banner (suijin/assets/banner.txt), rendered
# the way suijin renders it at boot: cyan everywhere, the eye mark bright white,
# the block wordmark underneath. EYE_MARKS is the banner module's own list.
EYE_MARKS=("NNOT" "G CEK" "RTRO")
banner() {
  printf "\n"
  if [ "$SPIN" = 1 ]; then
    local line mark pre post
    for line in "${SUI_ART[@]}"; do
      mark=""
      for m in "${EYE_MARKS[@]}"; do case "$line" in *"$m"*) mark="$m"; break;; esac; done
      if [ -n "$mark" ]; then
        pre=${line%%"$mark"*}; post=${line#*"$mark"}
        printf "${CYAN}%s${OFF}${WHITE}%s${OFF}${CYAN}%s${OFF}\n" "$pre" "$mark" "$post"
      else
        printf "${CYAN}%s${OFF}\n" "${line%"${line##*[![:space:]]}"}"
      fi
    done
    printf "\n"
    for _ln in "${WORDMARK[@]}"; do printf "  ${CYAN}${BOLD}%s${OFF}\n" "$_ln"; done
  else
    printf "  ${DIM}(the Sui banner needs a color terminal)${OFF}\n"
  fi
  printf "\n  ${CYAN}autonomous red teaming & bug bounty hunting${OFF}\n"
  printf "  ${DIM}fake install — nothing is installed · try: --fail · --plain${OFF}\n\n"
}

# The plan preview: what the next 8 steps will do, before doing it.
plan_preview() {
  printf "\n  ${BOLD}Your install${OFF}\n"
  kv "mode"    "$([ "$DEV_MODE" = dev ] && echo "dev  (live symlink to $DEV_SOURCE)" || echo "normal  (released source)")"
  kv "system"  "$CHOSEN_OS · $ARCH · packages via $PKG"
  kv "python"  "$PIP_BIN · venv at $INSTALL_DIR/venv"
  kv "tools"   "$TIER tier$([ "$TIER" = core ] && echo "  (python-only; --tools/--full adds the arsenal)")"
  kv "home"    "$INSTALL_DIR  ·  launchers in $BIN_DIR"
}

summary() {
  local mins=$(( ($(date +%s) - T_START) / 60 ))
  local secs=$(( ($(date +%s) - T_START) % 60 ))
  printf "\n${GREEN}${BOLD}"
  cat <<EOF
   ┌──────────────────────────────────────────────────────────┐
   │   ✔  install complete · ${TIER} tier · ${mins}m ${secs}s
   └──────────────────────────────────────────────────────────┘
EOF
  printf "${OFF}"
  kv "start"     "suijin"
  kv "verify"    "suijin doctor"
  kv "workspace" "$INSTALL_DIR  (reinstall-safe)"
  kv "more"      "re-run with --tools or --full for the arsenal"
  printf "\n"
}

# system package install helper (best effort, never aborts the install)
have() { command -v "$1" >/dev/null 2>&1; }
SUDO=""
if [ "$(uname -s)" = "Linux" ] && [ "$(id -u)" -ne 0 ]; then
  have sudo && SUDO="sudo"
fi
sys_install() {
  if have brew; then
    brew install -q "$@" 2>/dev/null || return 1
  elif have apt-get; then
    $SUDO apt-get update -qq >/dev/null 2>&1 || true
    $SUDO apt-get install -y -qq "$@" >/dev/null 2>&1 || return 1
  else
    return 1
  fi
}

banner

# ── 1/8 platform + preferences ─────────────────────────────────────────
step "install type + platform"

# FIRST question: normal (released) or dev (local tree) install?
#   --dev[=PATH] forces dev non-interactively; run from inside a
#   checkout and dev is the interactive DEFAULT.
DEV_MODE="use"
DEV_SOURCE=""
MODE_DEFAULT="use"
[ "$RUNS_FROM_CHECKOUT" = "1" ] && MODE_DEFAULT="dev"
if [ -n "$DEV_FLAG_SOURCE" ]; then
  DEV_MODE="dev"
  if [ "$DEV_FLAG_SOURCE" = "auto" ]; then
    [ "$RUNS_FROM_CHECKOUT" = "1" ] || fail "--dev passed but the script is not inside a Suijin checkout — use --dev=/path/to/tree"
    DEV_FLAG_SOURCE="$SCRIPT_DIR"
  fi
  DEV_SOURCE="$DEV_FLAG_SOURCE"
  if [ ! -f "$DEV_SOURCE/pyproject.toml" ] || [ ! -d "$DEV_SOURCE/suijin" ]; then
    fail "not a Suijin source tree (needs pyproject.toml + suijin/): '$DEV_SOURCE'"
  fi
  note "dev install from: $DEV_SOURCE"
elif [ -t 0 ] && [ -t 1 ]; then
  printf "  first things first — just press Enter to accept the detected default\n"
  ask_default "install type: (normal) released tool, or (dev) from a local source tree?" "$MODE_DEFAULT"
  case "$ANSWER" in
    dev|d|developer)
      DEV_MODE="dev"
      PATH_DEFAULT="$PWD"
      [ "$RUNS_FROM_CHECKOUT" = "1" ] && PATH_DEFAULT="$SCRIPT_DIR"
      ask_default "path to your local Suijin source tree" "$PATH_DEFAULT"
      RAW_PATH="$ANSWER"
      # sanitize: expand, resolve, validate structure
      DEV_SOURCE="$(printf '%s' "$RAW_PATH" | sed 's/[[:space:]]*$//;s/^[[:space:]]*//')"
      DEV_SOURCE="${DEV_SOURCE/#\~/$HOME}"
      if [ -z "$DEV_SOURCE" ] || [ "$DEV_SOURCE" = "/" ] || [ "$DEV_SOURCE" = "$HOME" ]; then
        fail "invalid source path: '$DEV_SOURCE'"
      fi
      DEV_SOURCE="$(cd "$DEV_SOURCE" 2>/dev/null && pwd)" || fail "cannot access: '$RAW_PATH'"
      if [ ! -f "$DEV_SOURCE/pyproject.toml" ] || [ ! -d "$DEV_SOURCE/suijin" ]; then
        fail "not a Suijin source tree (needs pyproject.toml + suijin/): '$DEV_SOURCE'"
      fi
      note "dev install from: $DEV_SOURCE (live symlink — edits are picked up)"
      ;;
    normal|n|use|u|*)
      DEV_MODE="use"
      ;;
  esac
else
  note "non-interactive run — install type: normal (released); use --dev for a local tree"
fi

DETECTED_OS="$(uname -s)"
case "$DETECTED_OS" in
  Darwin) DETECTED_LABEL="macos" ;;
  Linux)  DETECTED_LABEL="linux" ;;
  *) fail "unsupported OS: $DETECTED_OS — Windows is NOT supported; run Suijin inside the Box (suijin box build, README: The Box)" ;;
esac

if [ -t 0 ] && [ -t 1 ]; then
  ask_default "which OS are you installing on? (macos/linux)" "$DETECTED_LABEL"
  case "$ANSWER" in
    macos|mac|darwin|osx) CHOSEN_OS="macos" ;;
    linux|gnu/linux)      CHOSEN_OS="linux" ;;
    *) CHOSEN_OS="$DETECTED_LABEL"; warn "unrecognized choice — using detected '$DETECTED_LABEL'" ;;
  esac
  if [ "$CHOSEN_OS" != "$DETECTED_LABEL" ]; then
    warn "you chose '$CHOSEN_OS' but this machine detects as '$DETECTED_LABEL' — going with your choice for package selection"
  fi
else
  CHOSEN_OS="$DETECTED_LABEL"
  note "non-interactive run — OS auto-detected: $CHOSEN_OS"
fi

# pip preference (pip3 is the modern default; pip honored if chosen)
PIP_DEFAULT="pip3"; have pip3 || { have pip && PIP_DEFAULT="pip"; }
if [ -t 0 ] && [ -t 1 ]; then
  ask_default "which pip command do you use? (pip3/pip)" "$PIP_DEFAULT"
  case "$ANSWER" in
    pip3) PIP_BIN="pip3" ;;
    pip)  PIP_BIN="pip" ;;
    *)    PIP_BIN="$PIP_DEFAULT"; warn "unrecognized choice — using '$PIP_DEFAULT'" ;;
  esac
else
  PIP_BIN="$PIP_DEFAULT"
  note "non-interactive run — pip command: $PIP_BIN"
fi

ARCH="$(uname -m)"
PKG="none"
[ "$CHOSEN_OS" = "macos" ] && PKG="brew"
[ "$CHOSEN_OS" = "linux" ] && PKG="apt"

ok "$CHOSEN_OS ($ARCH), packages via $PKG, pip: $PIP_BIN, mode: $DEV_MODE"

printf "\n  ${BOLD}This machine${OFF}\n"
detect_row "python" python3 --version
detect_row "pip"    "$PIP_BIN" --version
detect_row "git"    git --version
have node && detect_row "node/npm" node --version
plan_preview

# ── 2/8 prerequisites — fully resolved, nothing left to the user ───────
step "resolving prerequisites (git, python3, build headers)"

if ! have git; then
  warn "git not found — installing"
  if [ "$CHOSEN_OS" = "macos" ] && ! have brew; then
    if [ -t 0 ]; then
      ask_default "Homebrew missing — install it now? (y/n)" "y"
      case "$ANSWER" in y|Y|yes) /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || warn "brew install failed";; esac
    else
      note "no brew and non-interactive — trying xcode command line tools for git"
      xcode-select --install >/dev/null 2>&1 || true
    fi
  fi
  sys_install git || warn "could not auto-install git — install it manually and re-run"
fi
have git && ok "git $(git --version 2>/dev/null | awk '{print $3}' || echo present)" || warn "git still missing (continuing — needed for clone)"

if ! have python3; then
  warn "python3 not found — installing"
  if [ "$CHOSEN_OS" = "macos" ]; then
    sys_install python@3.14 2>/dev/null || sys_install python3 || warn "python install failed — install python3 and re-run"
  else
    sys_install python3 python3-pip python3-venv python3-dev build-essential || warn "python install failed — install python3 and re-run"
  fi
fi
have python3 || fail "python3 could not be resolved automatically — install Python 3.10+ and re-run"
PYV=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
ok "python3 ${PYV}"

# Enforce the floor HERE, not four steps later. A stock macOS ships
# python3 3.9, which is below langgraph 1.x's own requirement — without
# this the install sailed through every prerequisite and then died in the
# dependency step with pip's "requires a different Python version",
# which reads like a resolver bug rather than "your interpreter is old".
PY_MAJOR=${PYV%%.*}
PY_MINOR=${PYV##*.}
# If the default python3 is too old, adopt the newest usable interpreter
# already on PATH before giving up. People routinely have a good Python
# installed under its minor-versioned name (Homebrew's python@3.12 ships
# `python3.12`, not `python3`) while `python3` still points at the system
# 3.9 — exactly the report we got. Using what is already installed beats
# making them fix their PATH first.
if [ "$PY_MAJOR" -lt 3 ] || { [ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 10 ]; }; then
  PYTHON_BIN=""
  for _cand in python3.14 python3.13 python3.12 python3.11 python3.10; do
    if have "$_cand" && "$_cand" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3,10) else 1)' 2>/dev/null; then
      PYTHON_BIN="$_cand"
      PYV=$("$_cand" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
      ok "python3 is too old — using $_cand ${PYV} from PATH instead"
      break
    fi
  done
  # every python3 call below must use the interpreter we settled on
  if [ -n "$PYTHON_BIN" ]; then
    python3() { command "$PYTHON_BIN" "$@"; }
  fi
  PY_MAJOR=${PYV%%.*}
  PY_MINOR=${PYV##*.}
fi
if [ "$PY_MAJOR" -lt 3 ] || { [ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 10 ]; }; then
  fail "python3 is ${PYV}, but Suijin needs 3.10 or newer (langgraph 1.x requires it).
       On macOS:  brew install python@3.12   then re-run this installer
       On Debian: sudo apt install python3.11 python3.11-venv
       ...or point PATH at a newer interpreter first."
fi

# venv capability: Debian/Ubuntu ships python3-venv separately — resolve it
if ! python3 -c "import venv" >/dev/null 2>&1; then
  warn "python3 venv module missing — installing"
  sys_install "python3-venv" "python${PYV}-venv" 2>/dev/null || warn "venv package unavailable"
  python3 -c "import venv" >/dev/null 2>&1 || fail "python3 venv unavailable — install python3-venv and re-run"
fi
ok "venv module ready"

# pip bootstrap on the chosen command (best effort; the venv has its own)
if ! have "$PIP_BIN"; then
  warn "$PIP_BIN not found — trying the other, then ensurepip"
  have pip3 && PIP_BIN="pip3" || { have pip && PIP_BIN="pip"; }
  have "$PIP_BIN" || python3 -m ensurepip --upgrade >/dev/null 2>&1 || sys_install python3-pip || true
  have "$PIP_BIN" || note "system $PIP_BIN unavailable — the installer venv carries its own pip (safe to continue)"
fi
ok "pip: $PIP_BIN"

# ── 3/8 source ─────────────────────────────────────────────────────────
step "fetching source"
# Medusa-era install migration: rename the old dir wholesale (marker kept).
# MUST run before mkdir -p $INSTALL_DIR (the guard checks non-existence).
if [ ! -d "$INSTALL_DIR" ] && [ -d "$HOME/.medusa" ]; then
  note "migrating legacy ~/.medusa -> $INSTALL_DIR"
  mv "$HOME/.medusa" "$INSTALL_DIR"
fi
mkdir -p "$INSTALL_DIR"
REPO_DIR="$INSTALL_DIR/repo"
if [ "$DEV_MODE" = "dev" ]; then
  # dev mode: symlink the local source (live-editable; no copying)
  note "dev mode: linking $DEV_SOURCE"
  rm -rf "$REPO_DIR"
  ln -sfn "$DEV_SOURCE" "$REPO_DIR"
  ok "linked to local source (edits are live)"
elif [ -d "$REPO_URL/.git" ]; then
  note "local source: $REPO_URL"
  rm -rf "$REPO_DIR"; cp -R "$REPO_URL" "$REPO_DIR"
  ok "copied local checkout"
elif [ -d "$REPO_DIR/.git" ]; then
  if git -C "$REPO_DIR" pull --ff-only >/dev/null 2>&1; then
    ok "updated existing checkout"
  else
    warn "pull failed (diverged?) — keeping current checkout"
  fi
else
  note "cloning $REPO_URL"
  git clone --depth 1 "$REPO_URL" "$REPO_DIR" >/dev/null 2>&1 \
    || fail "clone failed — check network or set SUIJIN_REPO"
  ok "cloned"
fi

# ── 4/8 workspace ──────────────────────────────────────────────────────
step "preparing agent workspace (durable — survives reinstalls)"
# The workspace IS ~/.suijin (v7.2 layout: config/ + engagements/ + logs/
# + cache/ under one home). Legacy content from the retired layouts (the
# ~/.suijin/workspace dir, repo suijin_agent copies, Medusa-era dirs) is
# folded in; no symlinks are created — the runtime retired them.
mkdir -p "$INSTALL_DIR/config" "$INSTALL_DIR/engagements" "$INSTALL_DIR/logs" "$INSTALL_DIR/cache"
for _ws in "$INSTALL_DIR/workspace" "$REPO_DIR/suijin_agent" "$REPO_DIR/suijin/suijin_agent" "$REPO_DIR/medusa_agent"; do
  if [ -d "$_ws" ] && [ ! -L "$_ws" ] && [ "$(ls -A "$_ws" 2>/dev/null)" ]; then
    cp -R "$_ws/." "$INSTALL_DIR/config/" 2>/dev/null || true
  fi
done
rm -rf "$REPO_DIR/suijin_agent" "$REPO_DIR/suijin/suijin_agent"
# the retired workspace husk never comes back
if [ -d "$INSTALL_DIR/workspace" ] && [ ! -L "$INSTALL_DIR/workspace" ]; then
  mv "$INSTALL_DIR/workspace" "$INSTALL_DIR/workspace.retired-old-install" 2>/dev/null || true
fi
ok "workspace ready at $INSTALL_DIR (reinstall-safe)"

# ── 5/8 python deps (venv health check + build-header retry) ───────────
step "creating virtualenv + installing python deps"
VENV="$INSTALL_DIR/venv"
# A venv belongs to the interpreter that created it. The old check only
# rebuilt when $VENV/bin/python was UNRUNNABLE, so a perfectly working
# venv from an older interpreter was reused forever: the installer would
# report "python3 3.12", then run pip inside a 3.9 venv and fail on
# langgraph 1.x with a message about "a different Python version" —
# which is exactly the confusing report we got. Compare VERSIONS, not
# just "does it run", and rebuild on any mismatch.
if [ -x "$VENV/bin/python" ]; then
  VENV_PYV=$("$VENV/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "broken")
  if [ "$VENV_PYV" != "$PYV" ]; then
    warn "existing venv is python ${VENV_PYV}, system python3 is ${PYV} — rebuilding"
    rm -rf "$VENV"
  fi
fi
if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV" || fail "venv creation failed"
fi
# Prove the venv is the interpreter we think it is, before blaming pip.
VENV_PYV=$("$VENV/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
[ "$VENV_PYV" = "$PYV" ] || fail "venv is python ${VENV_PYV} but python3 is ${PYV} — remove $VENV and re-run"
ok "venv interpreter python ${VENV_PYV}"
spin_row "pip upgrade" "$VENV/bin/pip" install --quiet --upgrade pip
if ! "$VENV/bin/pip" install --quiet -r "$REPO_DIR/suijin/requirements.txt"; then
  warn "dependency install failed — resolving build headers and retrying"
  if [ "$CHOSEN_OS" = "linux" ]; then
    sys_install build-essential "python${PYV}-dev" python3-dev || true
  else
    note "macOS: ensure Xcode command line tools are current (xcode-select --install)"
  fi
  "$VENV/bin/pip" install --quiet -r "$REPO_DIR/suijin/requirements.txt" \
    || fail "python deps failed after retry — see output above"
fi
NPKGS=$( "$VENV/bin/pip" list 2>/dev/null | wc -l | tr -d ' ' )
ok "venv ready with ${NPKGS} packages"

# ── 6/8 optional tools ─────────────────────────────────────────────────
TOOLS_TIER=(nmap gobuster ffuf sqlmap nikto whatweb sslscan amass subfinder nuclei)
FULL_TIER=(metasploit-framework hydra john hashcat medusa snmp redis impacket dnsrecon wafw00f dirsearch testssl.sh crackmapexec)

install_pkgs() {
  local want=("$@") miss=() have_now=()
  for p in "${want[@]}"; do
    if command -v "$p" >/dev/null 2>&1; then have_now+=("$p"); else miss+=("$p"); fi
  done
  [ ${#have_now[@]} -gt 0 ] && note "already present: ${have_now[*]}"
  [ ${#miss[@]} -eq 0 ] && return 0
  note "installing: ${miss[*]}"
  if have brew; then
    brew install -q "${miss[@]}" 2>/dev/null \
      || warn "some brew names differ on macOS — run 'suijin doctor' for hints"
  elif have apt-get; then
    $SUDO apt-get update -qq >/dev/null 2>&1 || true
    $SUDO apt-get install -y -qq "${miss[@]}" >/dev/null 2>&1 \
      || warn "some apt packages unavailable — run 'suijin doctor' for hints"
  else
    warn "no brew/apt — install manually: ${miss[*]}"
  fi
}

case "$TIER" in
  tools)
    step "installing common pentest tools (${#TOOLS_TIER[@]})"
    install_pkgs "${TOOLS_TIER[@]}"
    ok "tools tier done (missing ones will show hints in doctor)" ;;
  full)
    step "installing the FULL arsenal (${#TOOLS_TIER[@]} common + ${#FULL_TIER[@]} heavy)"
    install_pkgs "${TOOLS_TIER[@]}" "${FULL_TIER[@]}"
    ok "full tier done" ;;
  core)
    step "python-core tier — skipping binary tools"
    note "50+ pure-python tools work out of the box"
    note "add the arsenal later: re-run with --tools or --full" ;;
esac

# ── 7/8 launcher + PATH ────────────────────────────────────────────────
step "installing 'suijin' + 'suijind' launchers"
mkdir -p "$BIN_DIR"
LAUNCHER="$BIN_DIR/suijin"
cat > "$LAUNCHER" <<EOF
#!/usr/bin/env bash
# Suijin launcher — generated by install.sh
exec "$VENV/bin/python" "$REPO_DIR/suijin/modules/console/lib/cli.py" "\$@"
EOF
chmod +x "$LAUNCHER"
ok "launcher at $LAUNCHER"

# suijind — the daemon by another name. Same interpreter, same repo, no
# root, no service, no ports: it runs an engagement as a child process in
# YOUR session. (Bin dir is inside $HOME by default — no sudo anywhere.)
DAEMON_LAUNCHER="$BIN_DIR/suijind"
cat > "$DAEMON_LAUNCHER" <<EOF
#!/usr/bin/env bash
# Suijin daemon launcher — generated by install.sh
# No admin rights required: a detached child process in your own session.
exec "$VENV/bin/python" "$REPO_DIR/suijin/modules/console/lib/cli.py" suijind "\$@"
EOF
chmod +x "$DAEMON_LAUNCHER"
ok "daemon launcher at $DAEMON_LAUNCHER"

if [[ ":$PATH:" != *":$BIN_DIR:"* ]]; then
  if [ "${SUIJIN_NO_PATH_EDIT:-0}" = "1" ]; then
    warn "PATH not edited (SUIJIN_NO_PATH_EDIT=1) — add $BIN_DIR manually"
  else
    for rc in "$HOME/.zshrc" "$HOME/.bashrc"; do
      if [ -f "$rc" ] && ! grep -q "suijin PATH" "$rc" 2>/dev/null; then
        printf '\n# suijin PATH\nexport PATH="%s:$PATH"\n' "$BIN_DIR" >> "$rc"
        note "updated $(basename "$rc")"
      fi
    done
    export PATH="$BIN_DIR:$PATH"
  fi
fi

# ── 8/8 verify ─────────────────────────────────────────────────────────
step "verifying installation (suijin doctor)"
spin_row "suijin doctor" "$VENV/bin/python" "$REPO_DIR/suijin/modules/console/lib/cli.py" doctor
[ "$LAST_CLASS" = fail ] && warn "doctor reported issues above — usually missing optional tools"

summary
