#!/bin/sh
# Builds docrag_<version>_all.deb and docrag-<version>-1.noarch.rpm in ./dist
# Needs: dpkg-deb (Debian/Ubuntu) and/or rpmbuild (Fedora: rpm-build, Debian: rpm).
set -e
cd "$(dirname "$0")"

VERSION="${VERSION:-$(cat VERSION)}"
MAINTAINER="${MAINTAINER:-Daniel Vos <nozem79@users.noreply.github.com>}"
HOMEPAGE="${HOMEPAGE:-https://github.com/nozem79/docrag}"
LICENSE="${LICENSE:-GPL-3.0-or-later}"

SRC=src
PYVER=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' $SRC/docrag.py)
if [ "$PYVER" != "$VERSION" ]; then
    echo "Version mismatch: VERSION=$VERSION, src/docrag.py=$PYVER" >&2
    exit 1
fi
PK=packaging
OUT=dist
BUILD=$(mktemp -d)
trap 'rm -rf "$BUILD"' EXIT
STAGE="$BUILD/root"

# ---- put the files in place ----
install -d "$STAGE/usr/bin" "$STAGE/usr/sbin" "$STAGE/usr/share/docrag" \
           "$STAGE/etc/docrag" "$STAGE/usr/lib/systemd/user" "$STAGE/usr/share/doc/docrag" \
           "$STAGE/usr/share/docrag/i18n"
install -m 755 $PK/bin/docrag        "$STAGE/usr/bin/docrag"
install -m 755 $PK/bin/docrag-setup  "$STAGE/usr/sbin/docrag-setup"
install -m 644 $SRC/docrag.py $SRC/docrag_web.py $SRC/docrag_i18n.py $SRC/docrag.html $PK/requirements.txt "$STAGE/usr/share/docrag/"
install -m 644 $SRC/i18n/*.json     "$STAGE/usr/share/docrag/i18n/"
install -m 644 $SRC/sources.toml     "$STAGE/usr/share/docrag/sources.toml"
install -m 644 $SRC/sources.toml     "$STAGE/etc/docrag/sources.toml"
install -m 644 $PK/systemd/*         "$STAGE/usr/lib/systemd/user/"
install -m 644 MANUAL.md            "$STAGE/usr/share/doc/docrag/README.md"
install -m 644 HANDLEIDING.md       "$STAGE/usr/share/doc/docrag/HANDLEIDING.md"
install -D -m 644 $PK/desktop/docrag.desktop "$STAGE/usr/share/applications/docrag.desktop"
install -D -m 644 $PK/desktop/docrag.svg     "$STAGE/usr/share/icons/hicolor/scalable/apps/docrag.svg"
install -m 644 LICENSE              "$STAGE/usr/share/doc/docrag/LICENSE"
mkdir -p "$OUT"

subst() {
    sed -e "s|@VERSION@|$VERSION|g" -e "s|@MAINTAINER@|$MAINTAINER|g" \
        -e "s|@HOMEPAGE@|$HOMEPAGE|g" -e "s|@LICENSE@|$LICENSE|g" \
        -e "s|@RPMDATE@|$(LC_ALL=C date '+%a %b %d %Y')|g" -e "s|@SIZE@|$2|g" "$1"
}

# ---- .deb ----
if command -v dpkg-deb >/dev/null; then
    DEB="$BUILD/deb"
    cp -a "$STAGE" "$DEB"
    rm "$DEB/usr/share/doc/docrag/LICENSE"
    subst $PK/debian/copyright > "$DEB/usr/share/doc/docrag/copyright"
    printf 'docrag (%s) unstable; urgency=low\n\n  * Package built with build.sh\n\n -- %s  %s\n' \
        "$VERSION" "$MAINTAINER" "$(LC_ALL=C date -R)" | gzip -9n > "$DEB/usr/share/doc/docrag/changelog.gz"
    install -d "$DEB/DEBIAN"
    SIZE=$(du -sk --exclude=DEBIAN "$DEB" | cut -f1)
    subst $PK/debian/control.in "$SIZE" > "$DEB/DEBIAN/control"
    install -m 644 $PK/debian/conffiles "$DEB/DEBIAN/conffiles"
    install -m 755 $PK/debian/postinst $PK/debian/postrm "$DEB/DEBIAN/"
    (cd "$DEB" && find . -type f ! -path './DEBIAN/*' -printf '%P\0' | xargs -0 md5sum > DEBIAN/md5sums)
    dpkg-deb --root-owner-group --build "$DEB" "$OUT/docrag_${VERSION}_all.deb"
else
    echo "dpkg-deb not found: .deb skipped"
fi

# ---- .rpm ----
if command -v rpmbuild >/dev/null; then
    TOP="$BUILD/rpm"
    mkdir -p "$TOP/SPECS"
    subst $PK/rpm/docrag.spec.in > "$TOP/SPECS/docrag.spec"
    rpmbuild -bb --quiet --define "_topdir $TOP" --define "stagedir $STAGE" \
             --define "dist %{nil}" "$TOP/SPECS/docrag.spec"
    cp "$TOP"/RPMS/noarch/*.rpm "$OUT/"
else
    echo "rpmbuild not found: .rpm skipped"
fi

ls -l "$OUT"
