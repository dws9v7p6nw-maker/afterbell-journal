# Installing and updating Afterbell Journal on Windows

## What a new user sees

They download `Afterbell-Journal-Setup.zip`, unpack it, and double-click **Install Afterbell Journal**. It needs no admin rights.

The app isn't signed by a paid certificate, so Windows is careful with the download. What happens depends on the PC:

| The PC | What they see |
|---|---|
| Smart App Control **off** (most PCs) | Usually a blue "Windows protected your PC" window or an "Open File" warning with an unknown publisher. **More info → Run anyway** (or **Run**) goes on. |
| Smart App Control **on** (many newer Windows 11 PCs) | **Windows blocks the installer, and there is no "Run anyway".** Downloaded `.cmd`, `.bat` and shortcut files are always blocked there ([Microsoft's list](https://support.microsoft.com/en-US/Windows/Security/Threat-Malware-Protection/smart-app-control-has-blocked-an-app-with-a-dangerous-file-extension)). An unsigned `.exe` would be blocked as well. |

Windows' own words can differ a little between versions. This was read in Microsoft's documentation, not tried with a real
download. A zip isn't marked as downloaded on the PC it was built on, so it installs there even with Smart App Control on.

**Never tell people to switch Smart App Control off.**

There are tricks that would get an unsigned installer past this, such as hiding it behind a renamed signed program. Afterbell
Journal uses none of them: malware does the same, and it would put people's trust, and the app, at risk.

## The best free next step: the Microsoft Store

- A developer account for one person is
  [free](https://blogs.windows.com/windowsdeveloper/2025/09/10/free-developer-registration-for-individual-developers-on-microsoft-store/).
- Microsoft [signs the app for free](https://learn.microsoft.com/en-us/windows/apps/publish/faq/get-started-with-the-microsoft-store)
  when it is sent in as an MSIX package. (It doesn't sign `.exe` or `.msi` installers.)
- People then install it without any of the warnings above, also with Smart App Control on, and the Store updates it.

You have to make that account yourself, with your own Microsoft account. The MSIX package isn't made yet: it can be built from
the same files. Updates by the app itself switch themselves off in a Store copy.

Another free way is [SignPath Foundation](https://signpath.org/), which signs open source projects. They decide who gets in.

## Making a release

`python -I -B -X utf8 tools/build_release.py <output folder>` builds the packages, with the Python that runs the app. It signs
and uploads nothing.

**Updates are off in this code**: `UPDATE_URL` in `config.py` is empty, and the app says so under Help → About. To switch them
on for your own version, set it to your own site and make your own key pair, with its public half in `UPDATE_PUBLIC_KEY`.

Updates only work when `update.json` is signed (Ed25519) with the private half of `UPDATE_PUBLIC_KEY` in `update.py`. That
private key is not in this repository. For every next release, make `APP_VERSION` in `config.py` higher first.

The four files of a release, all of them needed each time:

| File | What it is for |
|---|---|
| `Afterbell-Journal-Setup.zip` | New users (about 63 MB) |
| `update.json` | Tells installed apps which version is newest. Signed with the update key |
| `app-<version>.zip` | The app's own files (about 2 MB): all that most updates download |
| `runtime-<id>.zip` | Python and the libraries (about 53 MB): only downloaded when they changed |

## How updates work

With an `UPDATE_URL`, the app looks for `update.json` when it starts and every 3 hours, with a plain request that says nothing about the user. A newer
version is downloaded in the background, checked (signature, size, SHA-256) and put beside the version that is running. The app
then offers **Restart to update**; unsaved changes are asked about first. Otherwise the new version opens at the next start.

- If the new version doesn't open, the old one comes back by itself and says so. The journal is copied before a new version
  opens for the first time (`journal.before-update.db` once it has), and put back if the new version had changed its layout.
- The app never goes to an older version, and an older version refuses a journal that a newer one has changed.
- Installed files are in `%LOCALAPPDATA%\Programs\Afterbell Journal`. The journal is somewhere else (`%APPDATA%\AfterbellJournal`), and
  removing the app in Windows' Settings leaves it alone.
- Up to version 1.1.0 the app had another name. A copy from then keeps its folders, so its journal isn't moved, and gets the
  new name on its shortcuts and in Windows' Settings (`take_new_name` in `update_setup.py`). Its old backups still open.

## What is in the package

`tools/build_release.py` copies the Python that runs it (signed by the Python Software Foundation) and only the parts the app
needs. Qt and Python are signed; NumPy is not, but it is the unchanged files that everyone gets from PyPI, and Smart App
Control knows them on this PC. An update to a brand-new version of NumPy could be blocked until Windows knows it, so test
a new runtime on a PC with Smart App Control on.

The licences are in the `licences` folder of the installed `runtime` and `launcher` folders. Qt and PySide6 are used under the
LGPL 3: they are unchanged, separate files that anyone may replace.
