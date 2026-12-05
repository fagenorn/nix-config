# The Mac Studio's memory budget: what the model may take and what is left for everything else.
# The host guide's `## Memory budget` explains the arithmetic; the declarations that must stay
# inside it (oMLX's ceiling, Colima's VM, the jetsam priority) read their numbers from here.
rec {
  # Physical memory of the host.
  totalGiB = 256;
  # The memory guard's fixed ceiling for the oMLX server.
  omlxCeilingGiB = 192;
  # How far the server's footprint may pass its ceiling before the budget stops holding.
  omlxOverCeilingGiB = 2;
  # The Colima VM's memory.
  colimaGiB = 8;
  # What the VM's host-side processes take beyond its memory.
  colimaOverheadGiB = 1;
  # Verification runs that may hold a slot at once, from the host declaration.
  verifySlots =
    (builtins.fromJSON (
      builtins.readFile ../../../home/common/agent-skills/host-declarations/eleven-m5.json
    )).verify_slots;
  # One verification run's memory (provisional). The per-tree samples show whether one run holds
  # it; the day line's peak tests only the aggregate budget.
  # No verify tree passed 1.7 GiB when measured, so 3 pays for four slots.
  verifyRunGiB = 3;
  # One CI job's memory (provisional, checked against the day line).
  ciJobGiB = 3;
  # What macOS and its daemons take (provisional, checked against the day line).
  macosGiB = 12;
  # The fseventsd share inside macosGiB, enforced by the trim daemon.
  fseventsdLimitGiB = 4;
  # What the agent's Claude sessions take together (4.5 GiB at the 24 Nov panic).
  agentSessionsGiB = 5;
  # Memory held back from every other use.
  floorGiB = 10;
  # Consecutive samples under the floor before the floor daemon ends a workload.
  floorSamples = 3;
  # Seconds a workload gets to exit on SIGTERM before SIGKILL.
  floorGraceSeconds = 5;
  # How far above the floor the floor daemon samples at the fast interval.
  floorMarginGiB = 16;
  # A fall in available memory between two samples that also earns the fast interval.
  floorFallGiB = 2;
  # Compressor plus unowned memory over which the floor daemon ends one agent workload whatever memory is
  # free. On 2 Dec the figure first crossed 117.9 GiB at 13:30 and reached 176.7 GiB at 13:48; the first
  # sample without oMLX is 13:49 (tests/fixtures/memory-floor/kill-windows.json), so 115 GiB catches
  # the earlier crossing.
  floorPressureGiB = 115;
  # The shortest time between two pressure kills, the restart's own gap so one edit keeps them equal.
  floorPressureGapMinutes = omlxRestartMinMinutes;
  # The smallest workload the floor daemon may end: a smaller tree frees too little to matter.
  floorMinTreeGiB = 1;
  # The floor daemon's sampling interval near the floor or while memory falls.
  fastSampleSeconds = 2;
  # The floor daemon's sampling interval otherwise.
  slowSampleSeconds = 10;
  # The footprint over which one workload is ended whatever memory is free.
  runBoundGiB = 24;
  # What the model and the floor leave for Colima, verification, CI and macOS.
  othersBudgetGiB = totalGiB - omlxCeilingGiB - omlxOverCeilingGiB - floorGiB;
  # The oMLX daemon's jetsam priority, above the kernel's default band (180, JETSAM_PRIORITY_DEFAULT), so
  # jetsam ends the agents' default-band processes first; memory-floor refuses values outside 181-210.
  omlxJetsamPriority = 190;
  # How often the fseventsd trim daemon restarts it.
  fseventsdRestartMinutes = 60;
  # Unowned memory (system footprint minus process footprints) over which the watcher alerts.
  unownedAlertGiB = 5;
  # The whole-tree footprint of one verification run over which the watcher alerts (provisional).
  verifyAlertGiB = 2.5;
  # Unowned plus compressor memory over which the watcher counts a sample toward a reactive oMLX restart.
  omlxRestartTriggerGiB = 25;
  # Consecutive samples over the trigger before the watcher asks for the restart.
  omlxRestartSamples = 3;
  # Available memory a restart needs, provisional: on 26 Nov
  # 138 of 160 samples over the trigger had at least 16 GiB free (provisional until more days show it).
  omlxRestartRoomGiB = 16;
  # The shortest time between the end of one reactive restart and the next.
  omlxRestartMinMinutes = 30;
}
