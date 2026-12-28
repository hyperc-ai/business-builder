# Ubuntu 24.04 and later let only programs with a profile make user namespaces. Two things here need them: Chromium's
# sandbox around the app's page, and bubblewrap around the robots (which inherit this profile). Nothing else changes.

abi <abi/4.0>,
include <tunables/global>

profile "${executable}" "/opt/${sanitizedProductName}/{${executable},${executable}-bin}" flags=(unconfined) {
  userns,

  # Site-specific additions and overrides. See local/README for details.
  include if exists <local/${executable}>
}
