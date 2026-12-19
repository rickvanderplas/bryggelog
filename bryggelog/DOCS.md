# Bryggelog

Track batches of cider, beer, mead and wine with manual readings.

- Multiple batches with type, status, start date, volume, yeast and OG.
- Readings with SG, temperature and a note.
- Calculated automatically: current SG, ABV ((OG − SG) × 131.25), apparent attenuation and a chart.
- The UI shows a notice when SG has been stable (within 0.001) for ~3 days.
- Finish a batch with an end date, final status (done or bottled) and optional final gravity (FG). Finished batches can be reopened.

SG can be entered as `1.050`, `1,050`, `1050` or `50` (gravity points).

Data is stored in `/data/bryggelog.db` and is included in Home Assistant backups.
The app is only reachable through its sidebar panel (ingress).
