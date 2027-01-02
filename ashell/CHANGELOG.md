# siboot's release notes

About › Release notes shows them, newest first.

## 2.6.4 (January 2027)

- **Sign-in no longer hangs on "Signing in".** Some of the anisette servers it needs are down, and siboot waited a
  minute for the first. It now goes on to the next after 6 seconds, and starts with ones that work.

## 2.6.3 (January 2027)

- **Sign-in gets past Apple's error -20970**, "Your account information was entered incorrectly". Since 1 January Apple
  refuses the serial number siboot signed in with, whatever the address. siboot now uses another (FrizzleM's siboot
  2.6.2). Apple may ask for a verification code again.
- SideStore gets the new number too. If its own sign-in stops at -20970, install it again with siboot, or give it a
  pairing file under Pairing.
- If you typed `C02000000000` yourself in Settings › Anisette server › Client config, reset it there.
- **"Your session has expired" (Apple code 1100) no longer leaves you stuck.** siboot gets a new session by itself and
  goes on, or asks you to sign in when you try again.

## 2.6.2 (December 2026)

- **Export certificate (.p12)** (Tools › Certificates, or `siboot certificate`): your team's signing certificate and key
  with Apple's chain, a provisioning profile when there is one, and a password, in Files and as one `.zip`.
- **Blockintouch keeps its keychain groups** when siboot signs it, so its Bedrock versions can have separate Xbox
  sign-ins. Install it again for that.

## 2.6.1 (December 2026)

- **Sign-in gets past Apple's error -29004 in seconds.** Apple turns down most new anisette identities made without a
  serial number, so siboot now makes them with one, as SideInstaller 2.7.3 does. If you're signed in, you stay signed in.
- A new SideStore that siboot installs gets the same serial number, so its own sign-in shouldn't stop there either.

## 2.6.0 (December 2026)

- **Customize an app before it's signed**: its name, icon, version and identifier, files shared in the Files app, older
  iOS versions allowed, extensions left out, and tweaks (`.dylib`, `.deb` or a zipped `.framework`) put into it. What
  you chose is applied again when siboot signs the app for a refresh.
- **Sign with a certificate of your own**: a `.p12` and its `.mobileprovision`, or an order from sideinstaller.net.
- **Location spoofing** (Tools › Location): set this iPhone's location from a map, a search or a saved place, play a GPX,
  KML or GeoJSON route, or plan one to drive at each street's speed limit, cycle or walk. It needs the Developer Disk
  Image, as JIT does.
- **Side by Side** (Tools): install SideInstaller, SideStore, LiveContainer, AltStore or an IPA on someone else's iPhone,
  on the same Wi-Fi network.
- **Ten languages**: English, Spanish, Italian, French, Portuguese (Brazil), Turkish, Vietnamese, Simplified Chinese,
  Japanese and Korean. siboot goes by the iPhone's, or the one picked in Settings.
- **Installs and tools go on** when you open another app or lock the iPhone.
- **More commands for Shortcuts**: `siboot install`, `apps`, `location`, `places`, `route`, `pairing`, `devmode` and
  `loopback`.
- **Several Apple IDs**: add more in Settings and pick the one to sign with. A refresh uses the one that signed each app.
- **Settings › Developer portal**: your team's App IDs, provisioning profiles, app groups, devices and certificates.
- **Sources** marks what's installed and what has an update, shows an app's screenshots and what's new, and keeps a
  source's apps when it can't be fetched.
- **Sideloaded apps** shows each app's provisioning profile, and the ones no app uses.
- **JIT** shows the app it's on for, how much memory it was given, and a button that quits it.
- Downloads that drop go on from where they stopped.
- **Report a problem** opens an issue on GitHub with the log filled in, without names, addresses or identifiers.
- Release notes in About, and a note on Install when a newer siboot is out.
- siboot's page is full screen in a-Shell.
- `siboot refresh` works from a Shortcut's Execute Long Command, with its progress.
- The anisette server's client config can be read from the server, changed, imported and exported.
- Device IP in Settings, for a LocalDevVPN whose addresses were changed.
- Sound effects, which Silent Mode mutes and Settings turns off.

### Fixed

- Starting could take 20 seconds when a name lookup was slow.
- Closing a finished message also closed the last install's remaining steps.
- Links in an IPA that lead out of the app are left out of what's signed.
- A certificate's long name no longer runs under its button.

## 2.5.0 (December 2026)

- **No VPN needed** with a pairing file made on a computer that holds a lockdown record. Loopback is then the backup.
- Sign-in gets past Apple's errors -20970 and -29004, and says why Apple couldn't be reached.
- Pairing takes five tries for the code, works on a Wi-Fi with IPv6 alone, and says what to do when no port answers.
- The pairing file is written into every copy of an app.
- **Pause to switch VPNs**, for where Apple is only reached through another VPN.
- An app made for a newer iOS is stopped before it's signed, and Cancel ends a download at once.
- Import a certificate made on another device.
- Sources lists the versions your iOS runs.
- A search in JIT, and siboot's colors in Settings.

### Fixed

- iOS 27.3 was read as 28.3.
- A disk image cut short was kept as if it were whole.

## 2.4.0 (December 2026)

- **iOS 17 to 26**: siboot connects with a pairing file made on a computer.
- JIT serves apps as StikDebug does, with a script for each app, and turns it on for apps inside LiveContainer.
- JIT works below iOS 26.4, with Xcode's personalized disk image.
- SideInstaller is handed the certificate it was signed with.

## 2.3.0 (December 2026)

- **Loopback through WireGuard**, now that LocalDevVPN is gone from the App Store.

## 2.2.0 (December 2026)

- **Mobile Data Mode** (beta), for when there's no Wi-Fi around.

## 2.1.1 (December 2026)

- SideStore's certificate opens when SideStore wrote it with an empty password.
- JIT's disk image comes from jsDelivr when GitHub doesn't answer.

## 2.1.0 (December 2026)

- **`siboot refresh`**, for a Shortcut that refreshes your apps.
- Pairing goes on after iOS stopped a-Shell, and lists what to check when “Pair with siboot” doesn't show.
- An IPA's Apple Watch app, and what macOS adds to IPAs, are left out of signing.

## 2.0.1 (December 2026)

- Signing in with a code Apple sends by text message or call works.
- siboot runs in a-Shell mini too.

## 2.0.0 (December 2026)

- siboot runs in a-Shell.
