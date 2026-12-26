#!/bin/bash
# `ferry app build`, `ferry app update` and `ferry app install` against fake Android build tools and a fake adb.
source "$(dirname "$0")/lib.sh"

count_calls() { calls_matching "$1" | wc -l | tr -d ' '; }
one_device() { printf 'List of devices attached\nPIXEL123\tdevice\n' > "$S/adb_devices"; }
relay_url() { echo "$1" > "$HOMEDIR/.config/ferry/relay_url"; }
file_mode() { stat -f '%Lp' "$1"; }

# --- app build -----------------------------------------------------------------------------------

test_build_runs_the_toolchain_in_order_and_prints_the_apk() {
  ferry app build
  assert_rc 0 "build"
  assert_eq "$FDIR/.build/ferry.apk" "$OUT" "apk path"
  assert_file "$FDIR/.build/ferry.apk" "signed apk"
  local order
  order="$(calls_matching '^(aapt2|javac|d8|zipalign|keytool|apksigner) ' | awk '{print $1 " " $2}' | tr '\n' ',')"
  assert_eq "aapt2 compile,aapt2 link,javac -nowarn,d8 --release,zipalign -f,keytool -genkeypair,keytool -list,apksigner sign," "$order" "tool order"
}

test_build_passes_sdk_versions_and_a_numeric_version_code() {
  ferry app build
  local link code
  link="$(calls_matching '^aapt2 link')"
  assert_contains "$link" "--min-sdk-version 30 --target-sdk-version 36" "sdk levels"
  assert_contains "$link" "-I $SDK/platforms/android-36.1/android.jar" "platform jar"
  code="$(sed -n 's/.*--version-code \([0-9]*\) .*/\1/p' <<< "$link")"
  [[ "$code" =~ ^[0-9]+$ && "$code" -gt 0 ]] || fail "version code [$code] is not a positive number"
  assert_contains "$link" "--version-name 1.$code" "version name follows the code"
  assert_contains "$(calls_matching '^javac')" "--release 17 -classpath $SDK/platforms/android-36.1/android.jar" "javac release and classpath"
  assert_contains "$(calls_matching '^d8')" "--release --min-api 30" "d8 flags"
}

test_build_signs_with_the_keystore_alias() {
  ferry app build
  assert_contains "$(calls_matching '^apksigner')" "--ks $HOMEDIR/.config/ferry/release.keystore" "keystore"
  assert_contains "$(calls_matching '^apksigner')" "--ks-key-alias ferry" "alias read from the keystore"
}

test_build_creates_keystore_once_with_private_mode() {
  ferry app build
  assert_eq "600" "$(file_mode "$HOMEDIR/.config/ferry/release.keystore")" "keystore mode"
}

test_build_never_replaces_an_existing_keystore() {
  echo precious > "$HOMEDIR/.config/ferry/release.keystore"
  ferry app build
  assert_rc 0 "build"
  assert_eq "precious" "$(cat "$HOMEDIR/.config/ferry/release.keystore")" "keystore untouched"
  assert_eq "0" "$(count_calls '^keytool -genkeypair')" "no new key"
}

test_build_clears_stale_outputs() {
  mkdir -p "$FDIR/.build/classes" "$FDIR/.build/gen" "$FDIR/.build/dex"
  touch "$FDIR/.build/classes/Stale.class" "$FDIR/.build/gen/Stale.java" "$FDIR/.build/dex/stale.dex"
  ferry app build
  assert_no_file "$FDIR/.build/classes/Stale.class" "stale class"
  assert_no_file "$FDIR/.build/gen/Stale.java" "stale generated source"
  assert_no_file "$FDIR/.build/dex/stale.dex" "stale dex"
}

test_build_needs_the_android_platform_jar() {
  rm "$SDK/platforms/android-36.1/android.jar"
  ferry app build
  assert_rc 1 "build"
  assert_contains "$ERR" "Android SDK missing" "message"
  assert_eq "0" "$(count_calls '^aapt2')" "toolchain not started"
}

test_build_reports_javac_failure() {
  touch "$S/javac_fail"
  ferry app build
  assert_rc 1 "build"
  assert_contains "$ERR" "javac failed" "message"
  assert_eq "0" "$(count_calls '^d8')" "no dexing after a failed compile"
}

test_build_hides_javac_notes_but_not_errors() {
  ferry app build
  assert_not_contains "$OUT$ERR" "Note:" "javac notes filtered"
}

# --- app update ----------------------------------------------------------------------------------

test_update_hands_the_build_to_the_hub() {
  start_ctl_hub real-ok || return
  ferry app update
  assert_rc 0 "update"
  assert_eq "update 77: sent 77" "$OUT" "what the hub did"
  assert_file "$HOMEDIR/.config/ferry/outbox/ferry.apk" "apk for the hub"
  assert_eq "77" "$(cat "$HOMEDIR/.config/ferry/outbox/version")" "version code"
  assert_eq "0" "$(count_calls '^adb ')" "no adb"
}

# --- app install ---------------------------------------------------------------------------------

# The app turns its service on only while capturing, so install must never leave it in the list.
installed_a11y() { sed -n 's/^adb .*settings put secure enabled_accessibility_services \(.*\)/\1/p' "$LOG"; }

test_install_sets_the_phone_up_end_to_end() {
  one_device
  relay_url wss://relay.test
  ferry app install
  assert_rc 0 "install"
  assert_contains "$OUT" "installed 1.2345" "version read back (CR stripped)"
  assert_contains "$OUT" "configured for wss://relay.test." "relay"
  local c; c="$(calls)"
  assert_contains "$c" "adb -s PIXEL123 install -r $FDIR/.build/ferry.apk" "install"
  assert_contains "$c" "shell pm grant com.anurag.ferry android.permission.READ_LOGS" "READ_LOGS"
  assert_contains "$c" "shell pm grant com.anurag.ferry android.permission.POST_NOTIFICATIONS" "POST_NOTIFICATIONS"
  assert_contains "$c" "shell appops set com.anurag.ferry SYSTEM_ALERT_WINDOW allow" "overlay"
  assert_contains "$c" "shell dumpsys deviceidle whitelist +com.anurag.ferry" "doze whitelist"
  assert_contains "$c" "shell cmd netpolicy add restrict-background-whitelist 10234" "data saver whitelist with the app uid"
  assert_contains "$c" "shell pm grant com.anurag.ferry android.permission.WRITE_SECURE_SETTINGS" "may toggle its screenshot service"
  assert_contains "$c" "shell appops set com.anurag.ferry REQUEST_INSTALL_PACKAGES allow" "may install apps"
  assert_contains "$c" "shell cmd statusbar add-tile com.anurag.ferry/.ClipTile" "tile"
  assert_contains "$c" "shell am start -n com.anurag.ferry/.MainActivity" "app started"
}

test_install_hands_the_token_and_relay_to_the_app() {
  one_device
  relay_url wss://relay.test
  ferry app install
  local tok; tok="$(cat "$HOMEDIR/.config/ferry/token")"
  [[ "$tok" =~ ^[0-9a-f]{64}$ ]] || fail "token [$tok] is not 64 hex characters"
  assert_eq "600" "$(file_mode "$HOMEDIR/.config/ferry/token")" "token mode"
  assert_contains "$(calls)" "am broadcast -a com.anurag.ferry.CONFIGURE -n com.anurag.ferry/.ConfigReceiver --es relay wss://relay.test --es token $tok" "broadcast"
}

test_install_reuses_the_existing_token() {
  one_device
  relay_url wss://relay.test
  printf 'abc123\n' > "$HOMEDIR/.config/ferry/token"
  ferry app install
  assert_eq "abc123" "$(cat "$HOMEDIR/.config/ferry/token" | tr -d '\n')" "token kept"
  assert_contains "$(calls)" "--es token abc123" "existing token sent without the newline"
}

test_install_without_a_relay_fails_after_app_is_installed() {
  one_device
  ferry app install
  assert_rc 1 "install"
  assert_contains "$ERR" "no relay yet: ferry relay deploy" "message"
  assert_eq "0" "$(count_calls 'am broadcast')" "no half configuration sent"
}

test_install_removes_the_old_phonelink_app_once() {
  one_device
  relay_url wss://relay.test
  touch "$S/old_pkg"
  ferry app install
  assert_contains "$OUT" "removed the old PhoneLink app" "migration message"
  assert_contains "$(calls)" "shell pm uninstall com.anurag.phonelink" "uninstall call"
}

test_install_leaves_phone_alone_when_old_app_is_absent() {
  one_device
  relay_url wss://relay.test
  ferry app install
  assert_not_contains "$OUT" "PhoneLink" "no migration message"
  assert_eq "0" "$(count_calls 'pm uninstall')" "nothing uninstalled"
}

test_install_accessibility_list_cases() {
  one_device
  relay_url wss://relay.test
  local svc="com.anurag.ferry/com.anurag.ferry.ShotService" old="com.anurag.phonelink/com.anurag.phonelink.ShotService"
  local cases=(
    "null|"
    "|"
    "other.app/Svc|other.app/Svc"
    "$old|"
    "$old:other.app/Svc|other.app/Svc"
    "other.app/Svc:$svc|other.app/Svc"
    "$svc|"
    "a/A:$old:b/B:$svc:c/C|a/A:b/B:c/C"
  )
  local c in want
  for c in "${cases[@]}"; do
    in="${c%%|*}"; want="${c#*|}"
    : > "$LOG"
    printf '%s\n' "$in" > "$S/a11y"
    ferry app install
    assert_eq "'$want'" "$(installed_a11y)" "accessibility list for [$in]"
  done
}

test_install_stops_before_changing_the_phone_when_install_fails() {
  one_device
  relay_url wss://relay.test
  echo "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]" > "$S/adb_fail_install"
  ferry app install
  assert_rc 1 "install"
  assert_eq "0" "$(count_calls 'pm grant')" "no permissions granted"
  assert_eq "0" "$(count_calls 'am broadcast')" "no configuration sent"
}

test_install_without_phone_builds_but_stops() {
  ferry app install
  assert_rc 1 "install"
  assert_contains "$ERR" "phone not reachable over adb" "message"
  assert_eq "0" "$(count_calls 'adb .*install')" "no install attempt"
}

test_install_aborts_when_the_build_fails() {
  one_device
  touch "$S/javac_fail"
  ferry app install
  assert_rc 1 "install"
  assert_eq "0" "$(count_calls '^adb ')" "adb never reached"
}

run_tests
