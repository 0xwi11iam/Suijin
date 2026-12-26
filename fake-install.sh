#!/usr/bin/env bash
#
# fake-install.sh — a LOOK-ALIKE of install.sh's wizard, with dummy data.
#
# It installs nothing. It exists so the wizard's look can be tried and tuned
# without touching a real machine: cyan text, a spinner on the right of every
# row, detected versions before installing, one row per dependency, and red
# failures with a specific message.
#
#   bash fake-install.sh            everything succeeds
#   bash fake-install.sh --fail     one python dep fails (the red path)
#   bash fake-install.sh --plain    no color/spinner (what a piped run shows)
#
# The real install.sh uses the same helpers (spin_row, detect_row) against
# real commands; this file swaps the commands for sleeps and canned errors.
set -uo pipefail

FAIL=0; PLAIN=0
for arg in "$@"; do
  case "$arg" in
    --fail)  FAIL=1 ;;
    --plain) PLAIN=1 ;;
    -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
  esac
done

# ── look ──────────────────────────────────────────────────────────────
BOLD=""; CYAN=""; GREEN=""; YELLOW=""; RED=""; DIM=""; OFF=""; WHITE=""; SPIN=0
if [ -t 1 ] && [ "$PLAIN" = 0 ]; then
  BOLD=$'\033[1m'; CYAN=$'\033[36m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'
  RED=$'\033[31m'; DIM=$'\033[2m'; OFF=$'\033[0m'; WHITE=$'\033[97m'; SPIN=1
fi
FRAMES=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏)
ROW_W=56   # the spinner column: every row's text is padded to here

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
'             |__/ '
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

# ── dummy commands (each prints its fake version / does its fake work) ──
d_python()  { sleep 0.3; echo "3.14.6 (python3)"; }
d_pip()     { sleep 0.2; echo "25.3"; }
d_node()    { sleep 0.2; echo "v22.12.0 · npm 10.9.2"; }
d_git()     { sleep 0.2; echo "2.47.1"; }
d_engine()  { sleep 0.3; echo "orbstack 2.1.0 (running)"; }
d_pkg()     { sleep 0.4; [ "$FAIL" = 1 ] && [ "$1" = "hashcat" ] && { echo "E: Unable to locate package hashcat"; return 100; }; [ "$1" = "nuclei" ] && { echo "WARN: nuclei installed without templates (run nuclei -update-templates)"; }; return 0; }
d_dep()     {
  local name="$1"
  sleep "0.$(( (RANDOM % 6) + 4 ))"
  if [ "$FAIL" = 1 ] && [ "$name" = "ladybug" ]; then
    printf "ERROR: Could not build wheels for ladybug, which is required to\ninstall pyproject.toml-based projects\n"
    return 1
  fi
  # shellcheck note: this must be the LAST statement only when it can't leak its
  # status as the function's exit code - an `&& echo` that is false returns 1,
  # which the row renderer reads as a non-fatal failure (that turned every dep
  # row yellow). Explicit return 0 keeps a successful dep green.
  if [ "$name" = "psutil" ]; then echo "WARN: psutil built without C speedups - slower, still works"; fi
  return 0
}
PY_DEPS=(fastapi uvicorn websockets requests rich pydantic langgraph \
  langgraph-checkpoint flask flask-cors PyJWT duckduckgo-search urllib3 \
  psutil huggingface_hub ladybug)

banner

printf "  ${BOLD}${CYAN}This machine${OFF}\n"
detect_row python d_python
detect_row pip d_pip
detect_row node/npm d_node
detect_row git d_git
detect_row engine d_engine
printf "\n"

rc=0
printf "  ${BOLD}${CYAN}Installing system tools${OFF}\n"
spin_row "nmap"       d_pkg nmap       ; [ "$LAST_CLASS" = fail ] && rc=1
spin_row "gobuster"   d_pkg gobuster   ; [ "$LAST_CLASS" = fail ] && rc=1
spin_row "nuclei"     d_pkg nuclei     ; [ "$LAST_CLASS" = fail ] && rc=1
spin_row "hashcat"    d_pkg hashcat    ; [ "$LAST_CLASS" = fail ] && rc=1
printf "\n"

printf "  ${BOLD}${CYAN}Installing python dependencies${OFF}\n"
for dep in "${PY_DEPS[@]}"; do
  spin_row "python dependency: ${dep}" d_dep "$dep"; [ "$LAST_CLASS" = fail ] && { rc=1; break; }
done
printf "\n"

if [ "$rc" = 0 ]; then
  printf "  ${GREEN}${BOLD}✔ done${OFF} ${DIM}· fake install complete · try: suijin${OFF}\n\n"
else
  printf "  ${RED}${BOLD}✖ install failed${OFF} ${DIM}· fix the row above and re-run${OFF}\n\n"
  exit 1
fi
