# innoextract

`innoextract` unpacks patches that come as an installer made with Inno Setup. It is not
part of Furokuya: Furokuya downloads the official 1.9 release (under 1 MB) the first time a
patch needs it, and keeps the program in `~/.local/share/furokuya/bin`. A download that is
not exactly the file described here is thrown away. An `innoextract` that is already in that
folder, such as the one Furokuya 0.4.1 and older brought along, or on the `PATH` is used as it is.

It is a 64-bit x86 Linux program and reads installers made with Inno Setup up to 6.2. Those
of 6.4 and 6.5 were tried and do not work; 6.3 has a new format too. Furokuya sees the format
in the file, and downloads nothing for an installer that innoextract cannot read.

    SHA-256 7a8ad941deeb0de8d1f804830f339fd17e27cfbce473615d79d1d65c106884e9
    BuildID 685029d4de72a886ce3f9c10aeb949bf5b7b717b (SHA-1)

`furokuya/inno_setup.py` has this checksum and the one of the release below.

## Where it comes from

It is `bin/amd64/innoextract` of the official innoextract 1.9 Linux release by Daniel
Scharrer. Its license, `license/innoextract.LICENSE`, is put beside it. The release also
holds the licenses of the libraries in the program.

The release is `innoextract-1.9-linux.tar.xz`, 890320 bytes:

    sha256sum  008efe5011476ccc4aae17c3e22038b5a1bc5c7aad2b9d4d869537bf3874d21f
    md5sum     33bdf359c62d4f88a51ae15048ea480e

- <https://constexpr.org/innoextract/files/innoextract-1.9-linux.tar.xz>
- <https://github.com/dscharrer/innoextract/releases/download/1.9/innoextract-1.9-linux.tar.xz>

Furokuya asks GitHub first, and the author's site when GitHub does not answer.

What was checked on 2026-12-25:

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
prints `OK` twice at the end.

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
  sha256sum -c <<SUMS
008efe5011476ccc4aae17c3e22038b5a1bc5c7aad2b9d4d869537bf3874d21f  $dir/$file
7a8ad941deeb0de8d1f804830f339fd17e27cfbce473615d79d1d65c106884e9  $dir/innoextract-1.9-linux/bin/amd64/innoextract
SUMS
)
```

`gpgv` must say `Good signature` and name the key above.
