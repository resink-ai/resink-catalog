#!/usr/bin/env bash
# A second, separately written computation of a sample of the answer key, in jq over the flat ledger dump
# (ledger.jsonl), sharing no code with shop/answer_key.py. Usage: acceptance/hand_check.sh GEN_DIR
set -euo pipefail
gen=${1:?usage: hand_check.sh GEN_DIR}
L="$gen/ledger.jsonl"
K="$gen/answer_key.json"
fail=0
check() { # name, jq value, key value (numbers are compared to the cent)
  a=$2; b=$3
  if [[ $a =~ ^-?[0-9.]+$ && $b =~ ^-?[0-9.]+$ ]]; then a=$(printf '%.2f' "$a"); b=$(printf '%.2f' "$b"); fi
  if [ "$a" == "$b" ]; then echo "agree     $1: $2"; else echo "DISAGREE  $1: jq $2, key $3"; fail=1; fi
}
# local month of a UTC instant: EDT (-4h) before 2026-11-01T06:00Z, else EST (-5h)
LM='def lmonth: (sub("\\+00:00$";"Z") | fromdateiso8601) as $t
  | ($t - (if $t < ("2026-11-01T06:00:00Z"|fromdateiso8601) then 14400 else 18000 end)) | todate[0:7];'
for m in 2026-08 2026-09 2026-10 2026-11; do
  # net sales = sum(gross - discount) of orders created in the month - sum(merchandise) of refunds made in it.
  # jq numbers are doubles: sum in cents as integers to stay exact.
  sales=$(jq -r -s --arg m "$m" "$LM"'
    ([.[] | select(.kind=="order" and .month==$m) | ((.gross|tonumber)*100|round) - ((.discount|tonumber)*100|round)] | add)
    - ([.[] | select(.kind=="refund") | select(.at_utc|lmonth==$m) | (.merchandise|tonumber)*100|round] | add // 0)
    | . / 100' "$L")
  key=$(jq -r --arg m "$m" '.monthly[$m].net_sales | tonumber | tostring' "$K")
  check "net sales $m" "$sales" "$key"
  orders=$(jq -s --arg m "$m" '[.[] | select(.kind=="order" and .month==$m)] | length' "$L")
  check "orders $m" "$orders" "$(jq -r --arg m "$m" '.monthly[$m].orders' "$K")"
done
fees=$(jq -r -s '[.[] | select(.kind=="stripe" and (.created_utc[0:7] | IN("2026-08","2026-09","2026-10"))) | (.fee|tonumber)*100|round] | add / 100' "$L")
check "Stripe fees Aug-Oct" "$fees" "$(jq -r '.questions[5].value|tonumber|tostring' "$K")"
units=$(jq -s -c '[.[] | select(.kind=="order" and (.month|IN("2026-08","2026-09","2026-10"))) | .lines[]] | group_by(.sku) | map({sku: .[0].sku, units: (map(.qty)|add)}) | sort_by(-.units, .sku) | .[0:3]' "$L")
check "top 3 products" "$units" "$(jq -c '.questions[3].value' "$K")"
payouts_oct=$(jq -r -s '[.[] | select(.kind=="bank" and .booked[0:7]=="2026-10" and .payout != null) | (.amount|tonumber)*100|round] | add / 100' "$L")
check "Stripe payouts in bank, October" "$payouts_oct" "$(jq -r '.bank.by_month["2026-10"].stripe_payouts_received|tonumber|tostring' "$K")"
exit $fail
