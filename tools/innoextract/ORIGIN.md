# innoextract in this folder

`innoextract` is a 64-bit x86 Linux program. It calls itself innoextract 1.9 and
reads installers made with Inno Setup up to 6.0.5.

    SHA-256 7a8ad941deeb0de8d1f804830f339fd17e27cfbce473615d79d1d65c106884e9
    BuildID 685029d4de72a886ce3f9c10aeb949bf5b7b717b (SHA-1)

`tests/test_bundled_innoextract.py` checks that the program still has this SHA-256.

## Where it comes from

It is the 64-bit program of the official innoextract 1.9 Linux release by Daniel
Scharrer. On 2026-12-25 these files were compared with that release, byte for byte,
and all are identical:

| Here | In the release |
|---|---|
| `innoextract` | `bin/amd64/innoextract` |
| `LICENSE` | `license/innoextract.LICENSE` |
| the 7 files in `license/` | `license/` |

`version` and this file are Furokuya's own.

The release is `innoextract-1.9-linux.tar.xz`, 890320 bytes:

    sha256sum  008efe5011476ccc4aae17c3e22038b5a1bc5c7aad2b9d4d869537bf3874d21f
    md5sum     33bdf359c62d4f88a51ae15048ea480e

- <https://constexpr.org/innoextract/files/innoextract-1.9-linux.tar.xz>
- <https://github.com/dscharrer/innoextract/releases/download/1.9/innoextract-1.9-linux.tar.xz>

What was checked:

- Both addresses give the same archive and the same signature file.
- The MD5 sum is the one on <https://constexpr.org/innoextract/>. The author
  publishes no SHA-256; the one above was worked out from the download.
- The OpenPGP signature is good. It was made on 2020-08-09 with the author's key
  `ADE9 6537 03D4 ADE0 E997  7581 2855 5A66 D7E1 DEC9`.

What was not checked: the key comes from the author's website, as the archive does.
The author's GitHub account names a key with the same ID, but does not give out the
key itself. Nobody has built the program from its source code to compare the two.

## How to repeat the check

Run this in the main folder of the repository. It needs `curl`, `gpg` and `tar`, and
prints `identical` at the end.

```bash
(
  set -e
  dir="$(mktemp -d)"
  file=innoextract-1.9-linux.tar.xz
  curl -fL -o "$dir/$file" "https://constexpr.org/innoextract/files/$file"
  curl -fL -o "$dir/$file.sig" "https://constexpr.org/innoextract/files/$file.sig"
  curl -fL -o "$dir/key.asc" https://constexpr.org/dscharrer.asc
  gpg --dearmor -o "$dir/key.gpg" "$dir/key.asc"
  gpgv --keyring "$dir/key.gpg" "$dir/$file.sig" "$dir/$file"
  tar -xJf "$dir/$file" -C "$dir"
  release="$dir/innoextract-1.9-linux"
  cmp "$release/bin/amd64/innoextract" tools/innoextract/innoextract
  cmp "$release/license/innoextract.LICENSE" tools/innoextract/LICENSE
  diff -r "$release/license" tools/innoextract/license
  echo identical
)
```

`gpgv` must say `Good signature` and name the key above.
