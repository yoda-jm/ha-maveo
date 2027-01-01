# Local mode: a stick without the Maveo cloud

The stick can work with an MQTT broker at home instead of the Marantec cloud. It has no
setting for that: a DNS rule sends it to the broker. The topics and the messages stay the
ones of [iot-mqtt.md](iot-mqtt.md).

**Status:** only `cli.py` has a local mode. The Home Assistant integration still needs the
cloud. `cli.py --local` was tested with a simulated stick on EMQX 5.8.6 and Mosquitto 2, not
yet with a real one.

## Who found this

This setup comes from the Home Assistant forum thread
[Maveo (garage door) integration](https://community.home-assistant.io/t/278761):

- **blind-coder** connected a stick to a private broker first, with Mosquitto and a Pi-hole
  DNS record ([41](https://community.home-assistant.io/t/278761/41)), and described the move
  to EMQX ([60](https://community.home-assistant.io/t/278761/60)).
- **kouli** found that the stick speaks MQTT over TLS
  ([40](https://community.home-assistant.io/t/278761/40)), does not check the server's
  certificate ([43](https://community.home-assistant.io/t/278761/43)), and uses the same
  `rsp` and `cmd` topics locally, plus `cloud_request`
  ([44](https://community.home-assistant.io/t/278761/44)).
- **baptiste_hl** made it work with EMQX in Home Assistant, opened and closed the door through
  it ([49](https://community.home-assistant.io/t/278761/49)), and shared the YAML
  ([50](https://community.home-assistant.io/t/278761/50)) and the steps
  ([52](https://community.home-assistant.io/t/278761/52)).

## How it works

```
stick ── MQTT over TLS, port 8883 ──> your broker <── MQTT, port 1883 ── cli.py, Home Assistant
```

| Topic | From | Content |
|---|---|---|
| `{device_id}/cmd` | you | Commands |
| `{device_id}/rsp` | the stick | Answers, and changes such as the door's |
| `{device_id}/cloud_request` | the stick | What it asks the cloud, such as a status report or a firmware update. Nobody answers it here |

## Setup

1. **Put the stick on the Wi-Fi** with the Maveo app, as usual.
2. **Run a broker** that listens with TLS on port 8883 and accepts clients without a valid
   account. The stick sends the user name `?SDK=C&Version=3.0.1` and an empty password
   ([53](https://community.home-assistant.io/t/278761/53)). A self-signed certificate is
   enough.
   - The **EMQX** app for Home Assistant works as installed. Do not add an authentication
     method to it: the stick would be refused.
   - The **Mosquitto** app for Home Assistant does not accept anonymous clients. Mosquitto
     installed elsewhere does, with `allow_anonymous true`.
3. **Redirect the stick** with a DNS rule from the server's name to the broker's address:
   - EU: `eu-central-1.iot-prod.marantec-cloud.de`
   - US: `us-west-2.iot-prod.marantec-cloud.de` (nobody reported trying it)

   The stick must use the DNS server that holds the rule. Give the stick a fixed address, and
   limit the rule to it if you can: the Maveo app and this integration use the same name to
   reach the cloud. In AdGuard Home, under **Filters > Custom filtering rules**, with the
   stick at 192.168.1.50 and the broker at 192.168.1.10:

   ```
   |eu-central-1.iot-prod.marantec-cloud.de^$client=192.168.1.50,dnsrewrite=192.168.1.10
   ```

   A local DNS record, in Pi-hole or a router, usually applies to the whole network.
4. **Restart the stick**: unplug it and plug it back in.

To go back to the cloud, remove the DNS rule and restart the stick.

## Try it with cli.py

No Maveo account is needed. `cli.py` is one more client of the broker: it uses its own client
id and only listens to the stick's messages, so an existing Home Assistant configuration keeps
working next to it.

```bash
python cli.py --local 192.168.1.10 devices                        # find the id of the stick
python cli.py --local 192.168.1.10 info <device_id>               # read all its values
python cli.py --local 192.168.1.10 control <device_id> light-on
python cli.py --local 192.168.1.10 control <device_id> status --listen 60   # watch its messages
python cli.py --local 192.168.1.10 bugreport <device_id>          # to paste in an issue
```

`control <device_id> garage-open` and `garage-close` move the door: watch it.

The port is 1883 unless you write `--local HOST:PORT`. If the broker asks this client for an
account, add `--local-user NAME`; the password comes from `MAVEO_LOCAL_PASSWORD` or a prompt.
This connection is not encrypted.

### How `devices` finds a stick

A stick answers only on a topic that holds its id, so it cannot be asked for that id.
`devices` listens to `+/rsp` and `+/cloud_request` until a stick says something, then asks
its name. To make it speak, turn the garage light on or off, move the door, or restart the
stick.

### No stick heard

- Look for the stick in the broker's list of clients. If it is missing, it still goes to the
  cloud (check the DNS rule, restart the stick) or the broker refuses it (check its log).
- If it is there, make it speak while `devices` listens. `--listen 300` leaves more time.
- The broker's access rules must allow this client to read `+/rsp` and `+/cloud_request`.
  EMQX's default rules do.

## Limits

- **The stick leaves the cloud.** The Maveo app and guest keys go through the cloud, so they
  should stop working for this stick, at home and away. Nobody has reported testing it.
- **The app does not switch to your broker.** It signs in to the cloud with an account, which
  a local broker does not know. It may also refuse the broker's certificate; that is to be
  confirmed.
- **Anyone who reaches the broker can open the door**, since it accepts anonymous clients.
  Never expose it to the internet, and keep guests and untrusted devices off its network.
- **No firmware update** should reach the stick while it is redirected: it asks the cloud for them.
- **A firmware update could end this**, if the stick starts to check the server's certificate.
- The outdoor weather comes from the cloud, so ventilation that depends on it may not work.
