# caldevo für Home Assistant

[English below](#english)

Diese Integration zeigt jeden Raum Deiner caldevo-Organisation als Thermostat in Home Assistant. Du siehst Ist- und
Zieltemperatur, ob gerade geheizt wird und ob es Meldungen gibt, und stellst die Zieltemperatur ein, auch aus
Automationen heraus.

## Installation

Über [HACS](https://hacs.xyz):

1. HACS › ⋮ › **Benutzerdefinierte Repositories** › `https://github.com/caldevo/ha-caldevo`, Typ **Integration**.
2. **caldevo** suchen, herunterladen und Home Assistant neu starten.

Ohne HACS: Den Ordner `custom_components/caldevo` in das Verzeichnis `custom_components` Deiner Home-Assistant-
Konfiguration kopieren und neu starten.

Voraussetzung ist Home Assistant 2025.8 oder neuer.

## Verbinden

1. In der caldevo-App: **Einstellungen › Home Assistant verbinden** öffnen und **Kopplungscode erzeugen**. Der Code
   ist 10 Minuten gültig und nur einmal verwendbar.
2. In Home Assistant: **Einstellungen › Geräte & Dienste › Integration hinzufügen › caldevo**. Den Server stehen
   lassen und den Kopplungscode eingeben.

Home Assistant bekommt Zugriff auf die Räume, die Du in dieser Organisation siehst, mit Deinen Rechten. Kein
Passwort verlässt die App. Die Verbindung erscheint in der App unter **Angemeldete Geräte**, dort kannst Du sie
jederzeit widerrufen. Für eine zweite Organisation fügst Du die Integration noch einmal mit einem Code aus dieser
Organisation hinzu.

War Home Assistant länger als 30 Tage offline oder wurde die Verbindung widerrufen, meldet Home Assistant
„Erneute Authentifizierung erforderlich“. Dann erzeugst Du in der App einen neuen Code für dieselbe Organisation.

## Was Du in Home Assistant bekommst

Jeder Raum ist ein Gerät, verknüpft mit einem Gerät für die Organisation.

| Entity                               | Inhalt                                                                              |
| ------------------------------------ | ----------------------------------------------------------------------------------- |
| `climate.<raum>`                     | Ziel- und Isttemperatur, Heizbetrieb (heizt / inaktiv). Nur Modus „Heizen“.         |
| `binary_sensor.<raum>_alarm`         | An, solange der Raum offene Meldungen hat, die Du auch in der App siehst.           |
| `binary_sensor.<raum>_heat_schedule` | An bei aktivem Heizplan; Attribute: nächste Änderung, nächste Zieltemperatur, pausiert bis. |
| `sensor.<raum>_valve_position`       | Ventilöffnung in %. Diagnose; standardmäßig nur für Betreuer aktiv.                 |
| `sensor.<raum>_transmission`         | Übertragungsstatus (OK, ausstehend, Warnung, Fehler). Diagnose, standardmäßig aus.  |
| `sensor.<organisation>_open_alarms`  | Nur für Betreuer: Anzahl offener Meldungen, Details in den Attributen.              |

Die Entity-IDs entstehen aus den englischen Namen; angezeigt werden die Namen in der Sprache Deines Home Assistant.

Unter **Konfigurieren** wählst Du Raumgruppen aus, wenn Du nicht alle Räume in Home Assistant haben willst. Neue
Räume aus der App erscheinen von selbst.

## Gut zu wissen

- **Die Thermostate übernehmen Änderungen erst beim nächsten Kontakt**, meist nach einigen Minuten. Home Assistant
  zeigt die neue Zieltemperatur sofort an; ob sie angekommen ist, siehst Du am Sensor „Übertragung“.
- **Der Heizplan gilt weiter.** Eine Zieltemperatur aus Home Assistant wirkt wie eine Änderung in der App: Beim
  nächsten Ereignis des Heizplans setzt er seine Temperatur. Wann das ist, steht am Sensor „Heizplan“.
- **Nicht zu oft ändern.** Funk-Thermostate dürfen nur wenige Nachrichten am Tag empfangen. Bis zum nächsten Kontakt
  wird nur der letzte Wert übertragen, trotzdem sollten Automationen die Zieltemperatur nicht im Minutentakt ändern.
  caldevo nimmt höchstens 30 Änderungen pro Minute an.
- Räume, die über die **Ventilöffnung** gesteuert werden (Inbetriebnahme), nehmen keine Zieltemperatur an. Stelle
  sie in der App wieder auf Temperatur um.
- Home Assistant fragt die Daten **einmal pro Minute** ab.

## Beispiel: Fenster offen, Heizung runter

```yaml
automation:
  - alias: Küche – Fenster offen
    triggers:
      - trigger: state
        entity_id: binary_sensor.kuchenfenster
        to: "on"
        for: "00:02:00"
    actions:
      - action: climate.set_temperature
        target:
          entity_id: climate.kuche
        data:
          temperature: 12
```

## Fehler melden

Bitte als [Issue](https://github.com/caldevo/ha-caldevo/issues) mit den Diagnosedaten (Integration caldevo › ⋮ ›
**Diagnosedaten herunterladen**). Tokens sind darin entfernt.

## Entwicklung

```bash
uv sync --group test
uv run pytest
uvx ruff check . && uvx ruff format --check .
```

Die Integration spricht nur mit der Integrations-API v1 (`/api/v1/integration`) und `POST /api/v1/session/refresh`.
Der Vertrag erlaubt neue Felder und Enum-Werte ohne neue Version; der Client ignoriert unbekannte Felder und behandelt
unbekannte Enum-Werte als unbekannt.

---

<a id="english"></a>

# caldevo for Home Assistant

This integration shows every room of your caldevo organisation as a thermostat in Home Assistant: current and target
temperature, whether it is heating, and whether there are alarms. You can set the target temperature, also from
automations.

## Installation

With [HACS](https://hacs.xyz): HACS › ⋮ › **Custom repositories** › `https://github.com/caldevo/ha-caldevo`, type
**Integration**; then download **caldevo** and restart Home Assistant. Without HACS, copy `custom_components/caldevo`
into your configuration's `custom_components` folder and restart. Requires Home Assistant 2025.8 or newer.

## Connect

1. In the caldevo app, open **Einstellungen › Home Assistant verbinden** (Settings › Connect Home Assistant) and
   create a pairing code (valid for 10 minutes, single use).
2. In Home Assistant, **Settings › Devices & services › Add integration › caldevo**, keep the server and enter the
   code.

Home Assistant gets access to the rooms you see in that organisation, with your rights, and appears in the app under
**Angemeldete Geräte** (signed-in devices), where you can revoke it. Add the integration once per organisation. After
a revocation or more than 30 days offline, Home Assistant asks you to re-authenticate with a new code.

## Entities

Each room is a device with a `climate` entity (heat mode only), an alarm and a heat schedule binary sensor, and
diagnostic sensors for the valve position and the transmission status. Caretakers also get an open-alarms sensor on
the organisation device. Room groups can be selected under **Configure**.

Thermostats receive changes at their next contact, usually within minutes; the heat schedule keeps applying its own
temperatures at its next event. Radio thermostats only accept a few messages per day, so don't let automations change
the target temperature every minute.

## License

[MIT](LICENSE)
