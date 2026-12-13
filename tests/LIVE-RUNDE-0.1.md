# Live-Runde vor Release 0.1 (R-1)

Eine gebündelte Testrunde, ca. 30–35 Minuten, Julian am Laptop (Mint 22.3 Cinnamon), Koordinator liest mit.
Deckt ab: S2-8, S2-13, S2-17, S2-10, S2-9, S2-16, S2-17b, S2-14, S2-4 (Küche), A-1.
**Nicht Teil dieser Runde:** `airplayctl uninstall` (S2-11), Neustart von PipeWire/pipewire-pulse/WirePlumber,
Beenden von Programmen per Namensmuster. Fällt Ton weg: „Allgemeiner Rückweg“ in `tests/LIVE-TESTS.md`.

**Bei jedem Fehler:** Uhrzeit notieren (`date +%T`) und kurz beschreiben, was zu sehen war.
Wo die Meldungen stehen:
- Im Fenster: **Diagnose → LETZTE EREIGNISSE** (Knopf „Diagnose kopieren“ kopiert alles).
- Der Tray schreibt Meldungen (`pipewire-airplay-gui: …`) auf die Fehlerausgabe: wurde er über den Dienst
  gestartet → `journalctl --user -u pipewire-airplay-gui-tray --since -30min`; heute läuft er von Hand gestartet
  (`~/.local/bin/pipewire-airplay-gui`), dann stehen sie im Terminal, aus dem er gestartet wurde.
- Suchdienst: `journalctl --user -u pipewire-airplay-gui-discover --since -30min`.

---

## 0 Vorbereitung (2 Min)

1. Läuft gerade Musik oder ein Meeting? Wenn ja: erst beenden oder Runde verschieben.
2. Prozessnummern notieren (Nachweis, dass nichts neu gestartet wird):
   ```bash
   date +%T; for u in pipewire pipewire-pulse wireplumber; do echo "$u $(systemctl --user show -p MainPID --value $u)"; done
   ```
   pipewire: ______  pipewire-pulse: ______  wireplumber: ______
3. Standardausgang und Lautstärken notieren:
   ```bash
   pactl get-default-sink; pactl list sinks short
   ```
   Standard: __________________________
4. **Lautstärke-Regel 20 %** (siehe LIVE-TESTS.md): Laptop-Lautsprecher und jedes Ziel, das gleich Ton bekommt,
   vor dem ersten Ton auf 20 % (alten Wert vorher mit `pactl get-sink-volume <name>` notieren):
   ```bash
   pactl set-sink-volume <name aus pactl list sinks short> 20%
   ```
   Wichtig auch für den **Laptop-Lautsprecher**: Block 4 kann den Standard dorthin umstellen.
5. Chrome mit einem Tab, der Musik abspielen kann (z. B. SoundCloud), noch **pausiert**. Claude-App läuft.

`[ ] ok  [ ] Fehler: ____`

---

## 1 Tray-Popup (S2-13, S2-8, S2-17) – ca. 8 Min

**Ziel:** Popup sieht aus wie Mockup „V2-Tray“, alle Knöpfe wirken, der Zustand stimmt mit der Wirklichkeit.

1. Standardausgang auf **Onkyo über Music Assistant** stellen: Linksklick auf die rote Note → in der Liste
   „Ausgang wählen“ den Onkyo-Eintrag „… | Music Assistant“ anklicken. Am Onkyo-Display Lautstärke ablesen.
2. **Linksklick** auf die rote Note in der Leiste.
   Erwartet: Popup erscheint direkt an der Leiste, Kopf mit Logo und „AirPlay“, Karte „Jetzt läuft“,
   Zielliste mit ● und ★. Klick neben das Popup schließt es.
   `[ ] ok  [ ] Fehler: ____`
3. **Zustand folgt Chrome (S2-17):** In Chrome **abspielen**, Popup öffnen.
   Erwartet: Karte „streamt“ (farbig), Ziel = Onkyo über Music Assistant, Ton kommt leise am Onkyo.
   In Chrome **pausieren**, Popup neu öffnen. Erwartet: „Pause“ mit ▶-Knopf.
   Chrome-Tab ganz anhalten bzw. schließen, ca. 10 s warten. Erwartet: „bereit“ bzw. „nichts aktiv“, Knöpfe ohne
   Wirkung sind ausgegraut (nicht klickbar, aber sichtbar).
   `[ ] ok  [ ] Fehler: ____`
4. Chrome wieder abspielen. Im Popup den runden **Pause**-Knopf drücken → Chrome pausiert. Noch einmal drücken
   → spielt wieder.
   `[ ] ok  [ ] Fehler: ____`
5. **Regler** im Popup langsam nach links/rechts ziehen. Erwartet: %-Zahl ändert sich, Onkyo wird hörbar
   leiser/lauter. Nicht über ca. 30 % gehen.
   `[ ] ok  [ ] Fehler: ____`
6. Popup zu. Maus über die rote Note, **Mausrad** zwei Rasten runter, eine hoch. Erwartet: Lautstärke folgt
   (Kontrolle im Popup).
   `[ ] ok  [ ] Fehler: ____`
7. **Ausgang wechseln:** Im Popup in „Ausgang wählen“ den Laptop wählen. Erwartet: Ton wechselt nach wenigen
   Sekunden auf den Laptop (leise), Karte zeigt „lokal“. Danach zurück auf Onkyo über Music Assistant.
   `[ ] ok  [ ] Fehler: ____`
8. **Trennen**-Pille drücken. Erwartet: Chrome pausiert, der Onkyo ist frei (am Onkyo-Display endet die
   AirPlay-Wiedergabe bzw. Music Assistant kann ihn wieder benutzen), Karte nicht mehr „streamt“.
   `[ ] ok  [ ] Fehler: ____`
9. **Rechtsklick** auf die rote Note. Erwartet: Menü mit Kopfzeile, Pause/Abspielen, Trennen, „Ausgang“ mit
   Auswahlpunkten, „Neu einlesen“, „Fenster öffnen …“, „Beenden“. **Nicht** „Beenden“ klicken.
   „Neu einlesen“ anklicken → keine Fehlermeldung, Ton in Chrome/Claude-App bleibt.
   `[ ] ok  [ ] Fehler: ____`

---

## 2 Großes Fenster (S2-10) – ca. 5 Min

**Ziel:** Fenster wie Mockup „Konzept 2.0“, Inhalte stimmen.

1. Im Popup „Alle Ziele …“ klicken (oder Rechtsklick → „Fenster öffnen …“).
   Erwartet: dunkle Kopfleiste mit Logo, links Ziele · Programme · Regeln · Diagnose.
2. **Ziele:** Kopfzeile mit Zusammenfassung (z. B. „N Ziele · … repariert“). Tabelle mit Punkt, Ziel, Wiedergabe,
   Lautstärke, Standard, ★. Zu sehen: Onkyo über MA, Onkyo direkt, Küche (pi4), sony-wohnzimmer, Lars Boxen.
   Music Assistant zeigt eine LAN-Adresse (z. B. 192.0.2.x) mit „repariert statt 172.17.0.1“, Küche „repariert statt fe80…“.
   `[ ] ok  [ ] Fehler: ____`
3. **Diagnose:** Ein Ziel anklicken. Erwartet: Prüfschritte mit Ergebnis und ein Urteil in einem Satz.
   `[ ] ok  [ ] Fehler: ____`
4. **Regeln:** Adressen und Ausgeblendete werden angezeigt (nur lesen, Bearbeiten kommt in Sprint 3).
   `[ ] ok  [ ] Fehler: ____`
5. **Hell/dunkel:** Das Fenster folgt dem Cinnamon-Thema. Optional: Systemeinstellungen → Themen → ein helles
   bzw. dunkles Thema wählen, Fenster färbt sich ohne Neustart um; danach Thema zurückstellen.
   Erwartet: in beiden gut lesbar, keine weißen Flächen mit weißer Schrift.
   `[ ] ok  [ ] Fehler: ____`

---

## 3 Ausblenden / Einblenden (S2-9, S2-16) – ca. 6 Min

**Ziel:** Häkchen „anzeigen“ wirkt sofort, auch wenn die Claude-App läuft; Wartefall mit Leiste „Jetzt anwenden“.

1. Claude-App läuft (ruhig), Chrome pausiert. Im Fenster, Bereich **Ziele**: bei **sony-wohnzimmer** (direkt)
   das Häkchen „anzeigen“ abwählen.
   Erwartet: innerhalb weniger Sekunden grau („Ausgeblendet – antippen zum Anzeigen“), verschwindet aus dem
   Cinnamon-Sound-Menü. Kein Warten, keine orange Leiste (es läuft ja kein hörbarer Ton darüber).
   Prüfen: `pactl list sinks short | grep -i sony` zeigt den direkten Ausgang nicht mehr.
   `[ ] ok  [ ] Fehler: ____`
2. Häkchen wieder setzen. Erwartet: Ausgang erscheint wieder (ggf. 5–10 s), Claude-App und Chrome haben noch Ton.
   `[ ] ok  [ ] Fehler: ____`
3. **Wartefall:** Chrome auf **Lars Boxen | Music Assistant** abspielen (vorher 20 %). Jetzt bei Lars Boxen
   „anzeigen“ abwählen.
   Erwartet: orange Leiste „Ausblenden/Einblenden wartet, weil über … Ton läuft.“ im Fenster **und** im Popup,
   Musik läuft weiter.
   Knopf „Jetzt anwenden (Ton setzt kurz aus)“ drücken. Erwartet: Spinner, Ton setzt kurz aus, Ausgang ist weg,
   Leiste verschwindet, Ereignis wird eingetragen.
   Danach Häkchen wieder setzen, Chrome pausieren.
   `[ ] ok  [ ] Fehler: ____`
4. **Schnellwahl:** „Nur über Music Assistant“ klicken. Erwartet: alle Direktwege (Onkyo direkt, sony direkt …)
   grau, nur „… | Music Assistant“-Ziele bleiben. Danach „Alle anzeigen“ → alles wieder da.
   `[ ] ok  [ ] Fehler: ____`
5. **Kommandozeile:** ID eines Ziels aus `airplayctl status` nehmen:
   ```bash
   airplayctl hide <id>            # Probelauf: sagt nur, was passieren würde
   airplayctl hide <id> --yes      # Fenster zeigt das Ziel nach kurzer Zeit grau
   airplayctl show <id> --yes      # wieder da
   ```
   `[ ] ok  [ ] Fehler: ____`

---

## 4 Alte Einrichtung: Onkyo direkt ausblenden (S2-17b) – ca. 3 Min

**Ziel:** Der Ausgang der alten Einrichtung (`raop_sink.Onkyo…`) verschwindet beim Ausblenden; war er Standard,
springt der Standard auf den Laptop-Lautsprecher.

1. Laptop-Lautsprecher steht auf 20 % (Vorbereitung Punkt 4). Chrome pausiert.
2. Im Popup **Onkyo direkt** als Ausgang wählen (damit er Standard ist). Prüfen:
   ```bash
   pactl get-default-sink; pactl list sinks short | grep -i onkyo
   ```
3. Im Fenster bei **Onkyo direkt** „anzeigen“ abwählen.
   Erwartet: der direkte Onkyo-Ausgang (auch `raop_sink.Onkyo…` der alten Einrichtung) ist weg;
   `pactl get-default-sink` zeigt den Laptop; Ereignis „Standardausgang auf Laptop umgestellt (vorher …)“.
   Im Fenster/Popup kein „verborgen · alte Einrichtung“ mehr für Onkyo direkt.
   `[ ] ok  [ ] Fehler: ____`
4. Rechtsklick → „Neu einlesen“. Erwartet: der alte Onkyo-Ausgang kommt nicht wieder (oder wird sofort wieder
   entfernt). Danach Onkyo direkt wieder einblenden und Standard zurück auf Onkyo über Music Assistant.
   `[ ] ok  [ ] Fehler: ____`

---

## 5 Ereignisse und Mixer (S2-14) – ca. 2 Min

1. Fenster → **Diagnose** → „LETZTE EREIGNISSE“. Erwartet: Einträge aus dieser Runde (gefunden/weg, streamt/
   beendet, Aktionen, apply/hide/show) mit Uhrzeit, neueste oben.
   `[ ] ok  [ ] Fehler: ____`
2. Fenster → **Programme** → „Erweiterten Mixer öffnen (pavucontrol)“. Erwartet: pavucontrol öffnet, Hinweis
   „liest alle Ausgänge mit“, Ereignis „mixer“. Zweiter Klick: „pavucontrol läuft schon.“
   pavucontrol danach **gleich wieder schließen** (es weckt sonst alle AirPlay-Lautsprecher, S2-7).
   `[ ] ok  [ ] Fehler: ____`

---

## 6 Küche-Hörtest leise (S2-4) – ca. 3 Min

1. Jemand ist in der Küche oder Julian hört hin. Ausgang **Küche** (pi4, direkt) vorher auf 20 %.
2. Im Popup „Küche“ als Ausgang wählen, in Chrome kurz abspielen (10 s), dann pausieren.
   Alternativ Testton: `pw-play --target <node.name von Küche> --volume 0.2 /usr/share/sounds/alsa/Front_Center.wav`
3. Erwartet: Ton nach 2–3 s in der Küche, nicht woanders. Im Fenster zeigt Küche eine LAN-Adresse (z. B. 192.0.2.77).
   Danach Standard zurück auf Onkyo über Music Assistant.
   `[ ] ok  [ ] Fehler: ____`  Verzögerung: ____ s

---

## 7 Autostart (A-1) – 1 Min (Neuanmeldung optional)

1. Nur nachsehen:
   ```bash
   systemctl --user is-enabled pipewire-airplay-gui-discover.service    # erwartet: enabled
   systemctl --user is-active  pipewire-airplay-gui-discover.service    # erwartet: active
   ls ~/.config/autostart/io.github.dajuly20.PipewireAirplayGui.desktop
   grep -E '^(Exec|Hidden|X-GNOME-Autostart-enabled)=' ~/.config/autostart/io.github.dajuly20.PipewireAirplayGui.desktop
   ```
   Erwartet: enabled + active; Datei da, kein `Hidden=true`.
   `[ ] ok  [ ] Fehler: ____`
2. **Optional, ganz am Ende nach Block 8:** abmelden, neu anmelden. Erwartet: rote Note erscheint von selbst,
   AirPlay-Ausgänge sind da. (Hinweis: der von Hand gestartete Tray ist dann durch den Autostart ersetzt.)
   `[ ] ok  [ ] Fehler: ____  [ ] nicht gemacht`

---

## 8 Abschluss (2 Min)

1. Prozessnummern vergleichen:
   ```bash
   date +%T; for u in pipewire pipewire-pulse wireplumber; do echo "$u $(systemctl --user show -p MainPID --value $u)"; done
   ```
   Erwartet: **gleich** wie in der Vorbereitung. (Die Nummer des Suchdienstes darf sich ändern.)
   `[ ] ok  [ ] Fehler: ____`
2. Chrome: ein Video kurz abspielen → Ton da? `[ ] ja  [ ] nein`
3. Claude-App: Ton und Mikrofon (z. B. Spracheingabe kurz antippen) → geht? `[ ] ja  [ ] nein`
4. Lautstärken auf Wunsch auf die notierten Werte zurück; Standardausgang wie gewünscht.

---

## 9 Neue Geräte ohne Tonabbruch (S3-1, 0.1.3) – ca. 6 Min

Vorher Prozessnummern wie in Block 0 notieren. Lautstärke am Onkyo leise (20 %).
1. Onkyo als Standardausgang, Musik läuft. Ein neues Gerät erscheint (z. B. AirCast-Brücke einschalten) oder ohne
   Klick abwarten, bis der Tray neu einliest. Erwartet: **kein** Abbruch, Musik spielt weiter, blaue Leiste
   „Neue Geräte gefunden … Jetzt übernehmen“. `[ ] ok  [ ] Fehler: ____`
2. Während die Musik läuft, „Jetzt übernehmen“ klicken. Erwartet: Ton setzt kurz aus und kommt auf **demselben**
   Ausgang zurück; der Onkyo spielt (Display nicht auf Pause). `[ ] ok  [ ] Fehler: ____`  Aussetzer: ____ s
3. Musik stoppen. Erwartet: spätestens etwa 60 s später ist das neue Gerät von selbst übernommen, die Leiste ist weg.
   `[ ] ok  [ ] Fehler: ____`
4. Ein AirCast-Duplikat (Name mit „+“) erscheint nicht als eigenes Ziel bzw. ist ausgeblendet. `[ ] ok  [ ] Fehler: ____`
5. Prozessnummern von pipewire, pipewire-pulse, wireplumber unverändert. `[ ] ok  [ ] Fehler: ____`

---

## 10 Gerät war aus – Neu verbinden (S3-11, 0.1.4) – ca. 4 Min

Vorher Prozessnummern notieren. Onkyo direkt (nicht über Music Assistant) als Ausgang, leise Musik aus Chrome.
1. Onkyo-Steckdose 30 s aus, dann wieder an. Erwartet: Das Tray zeigt nach wenigen Sekunden „Gerät nicht
   erreichbar (ausgeschaltet?)“ bzw. „Gerät nicht verbunden“ statt „streamt“. `[ ] ok  [ ] Fehler: ____`
2. Ohne Klick abwarten. Erwartet: nach mindestens 30 s verbindet das Tray von selbst neu, der Ton kommt zurück
   (Lautstärke am Onkyo prüfen, siehe S3-12). `[ ] ok  [ ] Fehler: ____`  Dauer bis Ton: ____ s
3. Gegenprobe Knopf: Steckdose noch einmal kurz aus/an, dann im Tray „Neu verbinden“ klicken. `[ ] ok  [ ] Fehler: ____`
4. `airplayctl status` zeigt für den Onkyo keine Meldung „Gerät nicht verbunden“ mehr. `[ ] ok  [ ] Fehler: ____`
5. Prozessnummern von pipewire, pipewire-pulse, wireplumber unverändert. `[ ] ok  [ ] Fehler: ____`

---

## Ergebnis

| Block | Backlog | ok | Fehler (Uhrzeit + Kurzbeschreibung) |
|---|---|---|---|
| 0 Vorbereitung | – | [ ] | |
| 1 Tray-Popup | S2-13, S2-8, S2-17 | [ ] | |
| 2 Großes Fenster | S2-10 | [ ] | |
| 3 Ausblenden/Einblenden | S2-9, S2-16 | [ ] | |
| 4 Onkyo direkt / alte Einrichtung | S2-17b | [ ] | |
| 5 Ereignisse + Mixer | S2-14 | [ ] | |
| 6 Küche-Hörtest | S2-4 | [ ] | |
| 7 Autostart | A-1 | [ ] | |
| 8 Abschluss (PIDs, Chrome, Claude) | harte Regel | [ ] | |
| 9 Neue Geräte ohne Tonabbruch | S3-1 | [x] | 13.12.: Direktweg Onkyo hörbar; vorher Zombie-Ausgang nach Stromtrennung (→ S3-11), Lautstärke sehr leise (→ S3-12) |
| 10 Gerät war aus – Neu verbinden | S3-11 | [ ] | 13.12. (Testbuild db719d4): Ton kam nach Strom aus/an von selbst zurück, Ausgang zweimal vom Suchdienst neu angelegt (14:28, 14:32; mDNS hatte das Gerät verloren, nicht die Automatik von S3-11), PIDs unverändert. Offen: Tray-Anzeige nicht festgehalten, Gegenprobe Knopf (Schritt 3) nicht gemacht |

Datum: ________  Beginn: ______  Ende: ______  Durchgeführt von: Julian + Koordinator
