# siboot-bt

A modified copy of [siboot](https://github.com/FrizzleM/siboot) by FrizzleM: SideInstaller's install
engine for a-Shell / a-Shell mini on iOS. All credit for siboot and SideInstaller goes to their
authors; see `ashell/README.md`, `ashell/THIRD_PARTY_NOTICES.md` and the SideInstaller License.
Non-commercial use only, under the same terms.

## Changes in this copy (clearly marked, as the licence asks)

- **Blockintouch support** (`ashell/siboot/blockintouch.py`, hooks in `install.py` and `app.py`):
  when the IPA is Blockintouch (bundle id `com.blockintouch.app`), signing fits its app ID to your
  certificate's profile, restores the `blockintouch://` URL scheme, and reports its entitlements,
  64 MB stack and `libhorizon_ios.dylib`.
- Install and update URLs point at this repository.

## Install (in a-Shell or a-Shell mini)

    curl -fsSL https://raw.githubusercontent.com/kiddreads/siboot-bt/main/ashell/install.sh | sh
