# Chelsy AI для iOS 17+

На macOS с Xcode, CocoaPods и Flutter задайте CHELSY_IOS_ORG (зарегистрированный reverse DNS). Запустите `bash build.sh`. Временный Xcode target Runner собирается из общего Flutter-клиента. Результат для симулятора находится в dist/Runner.app. Сценарий не меняет Android runner.

Для архива нужны действующие права Apple Developer, профиль, идентификатор приложения, ключи подписи в Keychain, CHELSY_TEAM_ID и абсолютный CHELSY_EXPORT_PLIST. Запуск через `bash build.sh --archive`. Перед распространением через App Store проверить иконки, Bundle ID, подпись, требования конфиденциальности, ATS, привязку Keychain к устройству, восстановление после фона и очистку кэша. Реальный iPhone, Files/Share и сборка Xcode пока не проверены. Установочного IPA в репозитории нет.
