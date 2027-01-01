# Signing and notarizing the Mac app

Without this, the Mac app is signed only "ad hoc". macOS then blocks it the first time, and people have to allow it
in **System Settings ▸ Privacy & Security ▸ Open Anyway** (or install with the Terminal command in the README, which
skips the prompt). With a Developer ID signature and Apple's notarization, the `.dmg` opens like any other app:
one "downloaded from the internet" note, with an **Open** button.

The release build is ready for it. It signs and notarizes only when the secrets below exist, so nothing changes until
they're added.

## What it takes

- An **Apple Developer Program** membership: 99 USD a year. The person who enrolls must be of legal age where they
  live. A school can enroll as an organization and ask Apple for a fee waiver.
- A Mac with Xcode or the Keychain Access app, to make the certificate once.

## Steps, once you have the membership

1. In Xcode ▸ Settings ▸ Accounts (or on developer.apple.com ▸ Certificates), create a **Developer ID Application**
   certificate. Export it from Keychain Access as a `.p12` file with a password.
2. On App Store Connect ▸ Users and Access ▸ Integrations ▸ App Store Connect API, create a key with the
   **Developer** role. Download the `.p8` file and note its Key ID and the Issuer ID.
3. On GitHub, open the repo's **Settings ▸ Secrets and variables ▸ Actions** and add:

| Secret | What goes in it |
| --- | --- |
| `MACOS_CERT_P12` | the `.p12` file, as base64: `base64 -i cert.p12 \| pbcopy` |
| `MACOS_CERT_PASSWORD` | the password you gave the `.p12` |
| `MACOS_SIGN_ID` | the certificate's name, like `Developer ID Application: Your Name (TEAMID)` |
| `NOTARY_KEY_P8` | the `.p8` file, as base64: `base64 -i AuthKey_XXXX.p8 \| pbcopy` |
| `NOTARY_KEY_ID` | the key's ID |
| `NOTARY_ISSUER` | the Issuer ID |

4. Run the **Release** workflow by hand (Actions ▸ Release ▸ Run workflow) and check that the two Mac builds pass the
   "Sign" and "Notarize" steps. Then tag a release as usual.

What the build does with them: it signs every library in the app, then the app, with the hardened runtime and
`packaging/entitlements.plist`; builds the `.dmg`; signs it; sends it to Apple's notary service and waits; then staples
the ticket to the `.dmg` and the app, so they open without a network check.
