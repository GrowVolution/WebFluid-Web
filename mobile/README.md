# WF Ocean for Android and iOS

This directory contains the Flutter app being prepared for release alongside WF Ocean.
It opens the Ocean account dashboard, where the signed-in user can access their purchases,
merchant tools, chat and the other apps available to their account. The host defaults to
`https://ocean.webfluid.dev`.

The app lives in `mobile/` at the WebFluid Web project root. Its SDKs are local path dependencies
under the sibling `additives/` directory. Install the project’s Additives before running Flutter.
The application id (Android) and bundle id (iOS) are `dev.webfluid.ocean`; the same value is the app signature and the SSO scheme.

The system picker handles uploads. The scanner requests camera access when opened and the
messaging and billing SDKs request notifications for their features.

The sign-in shows an info icon with the legal information passed as `UsersSDK.init(legal: …)`
(`AppConfig.legal`): GrowVolution e.V. as the sole operator, privacy policy
`https://growvolution.org/privacy`, terms `https://ocean.webfluid.dev/terms`.

## Run from the project root

```sh
cd mobile
flutter pub get
flutter run --dart-define=USERS_MOBILE_SECRET=<MOBILE_SECRET of the server's [auth] section>
```

Against a local server, forward the port and use the server's own origin:

```
adb reverse tcp:8000 tcp:8000
flutter run --dart-define=USERS_HOST=http://localhost:8000 --dart-define=USERS_INSECURE=true --dart-define=USERS_MOBILE_SECRET=<secret>
```

| Define                       | Default                      | Purpose                                                                                                                              |
|------------------------------|------------------------------|--------------------------------------------------------------------------------------------------------------------------------------|
| `USERS_HOST`                 | `https://ocean.webfluid.dev` | Server origin; also the Android app-link host                                                                                        |
| `USERS_MOBILE_SECRET`        | —                            | The server's `MOBILE_SECRET` (required)                                                                                              |
| `USERS_INSECURE`             | `false`                      | Allow HTTP and self-signed certificates during development; release builds always require HTTPS |
| `USERS_SIGNATURE`            | `dev.webfluid.ocean`         | App signature, listed in `USERS_MOBILE_SIGNATURES`                                                                                   |
| `USERS_SSO_REDIRECT`         | `dev.webfluid.ocean:/sso`    | SSO redirect (empty hides SSO)                                                                                                       |
| `USERS_CONTACT`              | —                            | Contact on the failure screen (empty hides it)                                                                                       |
| `USERS_LANG`                 | system                       | `en` or `de`                                                                                                                         |
| `USERS_THEME`                | `webfluid`                   | `webfluid` or the bundled `aurora`                                                                                                   |
| `USERS_THEME_MODE`           | `system`                     | `system`, `light` or `dark`                                                                                                          |
| `STRIPE_MERCHANT_IDENTIFIER` | —                            | Apple Pay merchant id (empty: no Apple Pay)                                                                                          |
| `STRIPE_TEST_ENVIRONMENT`    | `false`                      | Google Pay test environment                                                                                                          |
| `USERS_FCM_*`                | —                            | Push messages: `USERS_FCM_API_KEY`, `_APP_ID`, `_SENDER_ID`, `_PROJECT_ID`, or `USERS_FCM_NATIVE=true` for the native Firebase files |

## Host configuration

- `dev.webfluid.ocean` in `USERS_MOBILE_SIGNATURES` — first, if the camera should open
  this app from QR codes.
- `dev.webfluid.ocean:/sso` in `AUTH_PROVIDER_APP_REDIRECTS` for SSO.
- For camera app links: the SHA-256 fingerprint of the signing certificate for that build in `USERS_APP_LINK_FINGERPRINTS`
  (use the local debug certificate for development and the app signing certificate for distribution) and, for iOS, the team id in `USERS_APP_LINK_TEAM_ID`.
- Matching Stripe settings for the build environment. The merchant area needs the
  `STRIPE_CONNECT_ROLE`.
- For push messages (chat, payments, merchant messages): `USERS_PUSH_FCM_CREDENTIALS` of the same
  Firebase project.

## How it is configured

| Platform | Setting                                                                                                                                                                                                                                                                              |
|----------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| Android  | `applicationId` `dev.webfluid.ocean`, `FlutterFragmentActivity` for Stripe, Material Components themes, core-library desugaring and the notification action receiver |
| Android  | App-link intent filter for `https://<USERS_HOST>/users/app/` (`autoVerify`), `users-sdk` scheme, SSO callback activity, Flutter deep linking off                                                                                                                                     |
| iOS      | Bundle id `dev.webfluid.ocean`, Associated Domains `applinks:$(APP_LINK_HOST)` (set in `Flutter/*.xcconfig`), URL types `users-sdk` and `dev.webfluid.ocean`, Flutter deep linking off                                                                                               |

The [Users SDK platform guide](../additives/users/flutter_sdk/.agents/references/platform-setup.md) describes the native configuration.

## Release builds

From `mobile/`, use Flutter with Dart 3.13.4 or newer within the pinned SDK constraints, install the
local Additives and run `flutter pub get --enforce-lockfile`. Keep one JSON file per app and
environment outside the repository. For example, replace the values in the following file before
building. The mobile secret is compiled into the client and must be dedicated to the mobile handshake.
Stripe secret keys, webhook secrets and Firebase service accounts belong on the server.

```json
{
  "USERS_HOST": "https://ocean.webfluid.dev",
  "USERS_MOBILE_SECRET": "<match the public backend's [auth] MOBILE_SECRET>",
  "STRIPE_TEST_ENVIRONMENT": false
}
```

```sh
flutter build appbundle --release --dart-define-from-file=/path/to/release.json
flutter build ipa --release --dart-define-from-file=/path/to/release.json
```

- **Android.** Install Android SDK platform 37 and Android SDK Command-line Tools in SDK Manager.
  Check the Android toolchain with `flutter doctor -v`. Flutter uses the command-line tools to
  verify native debug symbols after Gradle generates the release bundle.
  Set `keyAlias`, `keyPassword`, `storeFile` and
  `storePassword` in the ignored `android/key.properties`; `storeFile` is absolute or relative to
  `android/app/`. An omitted properties file produces an unsigned build. Register the Play app
  signing certificate SHA-256 on the server for installed Play builds. For sideloaded builds use
  the certificate that signs the installation.
- **iOS.** Archive on macOS with Xcode. Select the distribution team and provisioning profile for
  the Runner bundle ID. Enable Associated Domains on the App ID. If changing the public domain,
  update `APP_LINK_HOST` in `ios/Flutter/Release.xcconfig` and `Debug.xcconfig`. Register the
  Apple Team ID on the backend.
- **Payments.** Use Stripe live publishable and secret keys and matching webhook signing secrets
  on the production backend. `STRIPE_TEST_ENVIRONMENT` selects the Google Pay environment. For
  Apple Pay enable the capability for Runner, select the provisioned Merchant ID, configure its
  payment processing certificate with Stripe and pass that same ID as `STRIPE_MERCHANT_IDENTIFIER`.
- **Push.** Include the matching `android/app/google-services.json` or add
  `ios/Runner/GoogleService-Info.plist` to Runner's Copy Bundle Resources. Set
  `USERS_FCM_NATIVE=true`. For iOS enable Push Notifications and provision its entitlement for the
  distribution App ID. Remote notifications are declared in Info.plist. Upload the APNs key to the
  same Firebase project and set its server service account in `USERS_PUSH_FCM_CREDENTIALS`.
- **Device verification.** On a release-signed device, sign in, follow a verified HTTPS app link,
  complete a test payment including its return to the app against a staging backend, and check
  delivery of a background push if configured. Use the final HTTPS host and signing identity for a
  sign-in and app-link smoke test before distribution.

## Layout

```
lib/
├── main.dart          # init, registerApp for every SDK, authenticate/orchestrate loop
├── app_config.dart    # dart-defines and appearance
└── aurora_theme.dart  # a second theme to switch to
```
