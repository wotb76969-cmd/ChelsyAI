#!/bin/bash
# Keep the existing Android runner untouched. Reuse its signed-in Flutter client.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${CHELSY_IOS_ORG:?Provide reverse-DNS organisation registered with Apple}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
flutter create --platforms ios --no-pub --org "$CHELSY_IOS_ORG" --project-name chelsy_ai_client "$work/mobile"
rm -f "$work/mobile/test/widget_test.dart"
cp -R Android_Client/{lib,fonts,test,pubspec.yaml,pubspec.lock,chelsy_logo.png} "$work/mobile/"
out="$PWD/iOS_Client/dist"
mkdir -p "$out"
cd "$work/mobile"
sed -i '' 's/IPHONEOS_DEPLOYMENT_TARGET = [0-9.]*/IPHONEOS_DEPLOYMENT_TARGET = 17.0/g' ios/Runner.xcodeproj/project.pbxproj
if [ -f ios/Podfile ]; then
  sed -i '' "s/^#* *platform :ios,.*/platform :ios, '17.0'/" ios/Podfile
fi
/usr/libexec/PlistBuddy -c 'Set :CFBundleDisplayName Chelsy AI' ios/Runner/Info.plist
flutter pub get --enforce-lockfile
flutter precache --ios
flutter analyze
flutter test
if [ "${1:-}" = "--archive" ]; then
  : "${CHELSY_TEAM_ID:?Apple team required}"
  : "${CHELSY_EXPORT_PLIST:?Provide absolute ExportOptions.plist path}"
  sed -i '' "s/PRODUCT_BUNDLE_IDENTIFIER =/DEVELOPMENT_TEAM = $CHELSY_TEAM_ID; PRODUCT_BUNDLE_IDENTIFIER =/g" ios/Runner.xcodeproj/project.pbxproj
  flutter build ipa --release --export-options-plist="$CHELSY_EXPORT_PLIST"
  cp build/ios/ipa/*.ipa "$out/"
  (cd "$out"; shasum -a 256 ./*.ipa > SHA256SUMS.txt)
else
  flutter build ios --simulator --debug
  ditto build/ios/iphonesimulator/Runner.app "$out/Runner.app"
fi
