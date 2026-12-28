# Fanimation FanSync (unofficial) for Home Assistant

Control Fanimation fans and lights that use the FanSync app from Home Assistant.

This is an unofficial integration. It is not made, supported or endorsed by Fanimation.
It talks to the same cloud service as the FanSync phone app, using the
[open-fansync](https://pypi.org/project/open-fansync/) library, so it needs an internet
connection and stops working if that service changes.

## What you get

For each device on your FanSync account, based on what its model supports:

- **Fan**: on/off, speed, direction, and mode (Normal / Fresh Air)
- **Light**: on/off, brightness, and color temperature on models that have it
- **Home Shield**: an on/off switch, under the device's configuration entities

Light-only FanSync controllers show up as lights.

## Installation

1. In HACS, open the menu, choose **Custom repositories**, and add
   `https://github.com/rotinom/open_fansync_ha` with type **Integration**.
2. Search HACS for **FanSync** and install it.
3. Restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration**, search for **FanSync**,
   and sign in with the email and password you use in the FanSync app.

## Fan speed normalization

Fanimation fans calibrate themselves when installed, so many never report 100%.
A fan that tops out at 87% shows 87% even when it is running as fast as it can.

Each fan has two settings under **Configuration** on its device page:

- **Normalize speed**: show the fan's real top speed as 100%.
- **Top speed**: the highest speed the fan reports, from 1 to 100%. It is learned
  automatically the first time you set the fan to 100% (even if it is already
  running flat out), or you can type it in. It is greyed out while Normalize speed
  is off, and kept for when you turn it back on.

The fan's `reported_speed` and `calibrated_top_speed` attributes show the raw values,
so you can check what normalization is doing.

## How state is updated

The integration keeps a websocket open to the FanSync cloud, and devices report their
changes over it as they happen, including changes made from the phone app or a wall
control. If the connection drops, the integration reconnects in the background:
quickly for the first few minutes, then once a minute. If the first quick retry
fails, its devices show as unavailable rather than showing state that may be out of
date, and commands fail at once with a "reconnecting" message. Once it is back, it
reads every device again. A full read also runs every 5 minutes in case a report is missed; change this
under **Configure**, or set it to 0 to rely on reports alone.

When you change something, Home Assistant shows the new value straight away and waits
for the device to report it. If the device doesn't confirm the change in time, Home
Assistant shows what the device actually reports instead, so a command that didn't
take effect doesn't stay on screen. How long it waits depends on **Poll the device
after a command**, under **Configure**:

- **On** (the default): it also reads the device every half second, and the device has
  about 3 seconds to confirm.
- **Off**: nothing is read, and the device has 10 seconds to report. This suits fans
  that are slow to answer.

There are two exceptions:

- If the device acknowledged the command but the cloud hasn't reported it yet, the
  new value stays.
- If the device refused the command, its real state is shown at once.

A fan asked for 100% that settles at its calibrated top speed (87%, say) counts as
confirmed.

## If Fanimation's certificate breaks

The integration checks the FanSync cloud's security certificate. If Fanimation lets it
expire or misconfigures it, Home Assistant shows a repair notice and keeps retrying.
To keep your fans working in the meantime, untick **Verify the cloud's certificate**
under **Configure**, or on the setup form when adding the integration. The connection
stays encrypted, but the server's identity isn't checked, so turn it back on once
Fanimation has fixed the certificate.

## Known limitations

- Only devices whose model appears in FanSync's published device list are supported;
  others are logged with their model number. Please open an issue with it.
- Timers and fan "learn load" are not exposed.
- Devices with more than one fan or light have not been tested against real hardware.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/pip install -e ../fansync   # optional: use a local open-fansync checkout
.venv/bin/pytest            # automated tests, no FanSync account needed
script/develop              # a local Home Assistant at http://localhost:8123
```

## License

GPL-2.0-only. See [LICENSE](LICENSE).
