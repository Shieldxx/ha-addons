# Game Studio

Shows one private page in the Home Assistant sidebar, also remotely through Home Assistant Cloud.
The page is not part of the app: another machine sends it in through Home Assistant, and the app
keeps the last one it received. When that machine is off, the last page stays readable.

## Setup

1. Install the app, start it and turn on **Show in sidebar**. There is nothing to configure.
2. Send a page with the action `hassio.app_stdin` (administrators only):

```yaml
action: hassio.app_stdin
data:
  app: <the app's slug, shown on its Info page>
  input:
    kind: page
    v: 1
    built: "2026-12-29T18:44:59+01:00"
    sha256: "<sha256 of the HTML document>"
    gz_b64: "<the HTML document, gzip, then base64>"
```

A page is refused when the checksum does not match, when it is larger than 3 MB or when it is not
an HTML document. The page already stored stays, and the reason is in the app's log.

## Security

Only the Supervisor's ingress gateway can reach the page, so it is protected by your Home
Assistant login. The app publishes no port and has no access to Home Assistant or the Supervisor.
Only an administrator can send a page.

The page is served sandboxed: its scripts run in an origin of their own, so they cannot read
Home Assistant's storage or cookies and cannot fetch anything. It may load fonts from Google
Fonts and open links in a new tab. The sandbox does not stop a page from navigating away, so
send only pages you made yourself. Keep the page self-contained: inline style and script, no
other files. The sidebar entry is shown to administrators only.
