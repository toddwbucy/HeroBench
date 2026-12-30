#!/bin/bash
# All tests, a class to a process. Its end is 0 when all are green.
cd "$(dirname "$0")"; out=$(mktemp -d); bad=0; ids=()
for c in Reading Playing Breaking SettingBack PlayingOn Outside; do
  python3 -W ignore test_play.py $c >$out/$c 2>&1 & ids+=($!:$c)
done
python3 test_messages.py >$out/Messages 2>&1 & ids+=($!:Messages)
for i in "${ids[@]}"; do wait ${i%%:*} || { bad=1; tail -${LINES_BAD:-25} $out/${i##*:}; }; echo "${i##*:}: $(grep -E '^Ran' $out/${i##*:}) $(tail -1 $out/${i##*:})"; done
exit $bad
