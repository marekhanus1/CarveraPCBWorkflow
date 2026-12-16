#!/bin/sh
# Generate a Carvera program from KiCad Gerbers without the GUI (run from the repo root):
python -m pcbcam --job-dir output \
    --front board-F_Cu.gbr --outline board-Edge_Cuts.gbr --drill board-PTH.drl
