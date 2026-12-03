# BEVID · Publier l'appli sur l'App Store (iPhone, iPad, Mac) et le Play Store

L'appli native est un projet **Capacitor 8** (`frontend/ios`, `frontend/android`) qui embarque le frontend React.
Les builds tournent sur **GitHub Actions** (`.github/workflows/native-builds.yml`) : aucun Mac n'est
indispensable pour compiler, mais certains réglages demandent un compte Apple et un compte Google.

## Ce qui est automatique

| Déclencheur | Android | iOS |
|---|---|---|
| Pull request qui touche l'appli native | APK de test | Build de contrôle sans signature |
| Onglet Actions → « Run workflow » (ou tag `v1.0.0`) | + AAB signé si le keystore est fourni | + archive signée envoyée sur TestFlight si la clé API est fournie |

Le numéro de build (versionCode Android, CFBundleVersion iOS) est le numéro d'exécution du workflow : il augmente tout seul.

## Mac

Pas de portage : l'appli iPhone/iPad est proposée sur le Mac App Store aux Mac **Apple Silicon** (macOS 11+),
sauf si on décoche l'option dans App Store Connect → Tarifs et disponibilité → « iPhone and iPad Apps on Apple Silicon Mac ».
Source : https://developer.apple.com/help/app-store-connect/manage-your-apps-availability/manage-availability-of-iphone-and-ipad-apps-on-macs-with-apple-silicon
Les Mac Intel ne sont pas couverts (il faudrait une version Mac Catalyst, non étudiée ici).

## Secrets GitHub à créer (Settings → Secrets and variables → Actions)

**iOS / Mac** (Apple Developer Program, 99 $/an) :
- `APPLE_TEAM_ID` : identifiant d'équipe (10 caractères).
- `ASC_KEY_ID`, `ASC_ISSUER_ID`, `ASC_KEY_P8_B64` : clé API App Store Connect (Users and Access → Integrations → App Store Connect API, rôle « App Manager » ou « Admin »), fichier `.p8` encodé en base64 (`base64 -i AuthKey_XXXX.p8`).
- Créer l'app dans App Store Connect avec l'identifiant `com.bevidcrm.app`.

**Android** (Google Play Console, 25 $ une fois) :
- `ANDROID_KEYSTORE_B64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD` : clé d'envoi.
  Générer une fois : `keytool -genkey -v -keystore release.keystore -alias bevid -keyalg RSA -keysize 2048 -validity 10000`, puis `base64 -w0 release.keystore`. **À sauvegarder hors du dépôt** : sans elle, plus de mise à jour possible (sauf réinitialisation via Play App Signing).
- `GOOGLE_SERVICES_JSON_B64` (facultatif) : `google-services.json` du projet Firebase en base64. Sans lui, les notifications push Android restent désactivées (l'appli ne plante pas).
- Le premier AAB s'envoie à la main dans Play Console (test interne).

## Exigences des stores vérifiées le 03/12/2026

- Apple : build avec **Xcode 26** / SDK iOS 26 depuis le 28/04/2026 → le workflow utilise le runner `macos-26`.
  https://developer.apple.com/support/upcoming-requirements/
- Google Play : nouvelles applis et mises à jour en **Android 16 (API 36)** depuis le 31/08/2026 → `targetSdkVersion = 36`.
  https://developer.android.com/google/play/requirements/target-sdk
- Capacitor 8 : Node 22, Xcode 26, iOS 15 minimum (15.5 pour le scan ML Kit), API 36.
  https://capacitorjs.com/docs/updating/8-0

## Tester sur un Mac (facultatif)

```
cd frontend && yarn install && yarn build && npx cap sync ios && npx cap open ios
```
Dans Xcode : choisir un iPhone, ou « My Mac (Designed for iPad) » sur un Mac Apple Silicon, puis ▶.
