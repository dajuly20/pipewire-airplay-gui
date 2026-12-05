"""Zustand für Tray und Fenster zusammenführen, Aktionen planen (ADR-0001 Abschnitt 1, ADR-0004).

``tray`` enthält die reine Logik (Ausgänge, „Jetzt läuft“, Menümodell, Trennen-Plan) und ``TrayMonitor``,
der den Zustand über den Runner im GLib-Loop einliest. Ohne gi importierbar.
"""
