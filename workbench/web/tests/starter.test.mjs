import assert from "node:assert/strict";
import test from "node:test";
import { formatStarter, matchesStarterSearch } from "../src/components/starter.ts";

test("formatStarter identifies current user as You while preserving full identity on hover", () => {
  const self = formatStarter("Anis.Khan@example.com", "anis.khan@example.com");
  assert.equal(self.kind, "self");
  assert.equal(self.isCurrentUser, true);
  assert.equal(self.label, "You");
  assert.equal(self.shortLabel, "You");
  assert.equal(self.detailLabel, "You");
  assert.equal(self.initials, "AK");
  assert.equal(self.tone, "self");
  assert.equal(self.tooltip, "Started by you (Anis.Khan@example.com)");
});

test("formatStarter handles local/legacy owner fallback cleanly for both local and named viewers", () => {
  const localOwner = formatStarter("owner", "owner");
  assert.equal(localOwner.kind, "self");
  assert.equal(localOwner.isCurrentUser, true);
  assert.equal(localOwner.label, "You");
  assert.equal(localOwner.initials, "Y");
  assert.match(localOwner.tooltip, /Started by you/i);

  const localEmpty = formatStarter("", "");
  assert.equal(localEmpty.kind, "self");
  assert.equal(localEmpty.label, "You");

  const ownerFromNamedViewer = formatStarter("owner", "alice@company.com");
  assert.equal(ownerFromNamedViewer.kind, "owner");
  assert.equal(ownerFromNamedViewer.isCurrentUser, false);
  assert.equal(ownerFromNamedViewer.label, "Owner");
  assert.equal(ownerFromNamedViewer.shortLabel, "Owner");
  assert.equal(ownerFromNamedViewer.detailLabel, "Owner");
  assert.equal(ownerFromNamedViewer.initials, "O");
  assert.equal(ownerFromNamedViewer.tone, "owner");
  assert.match(ownerFromNamedViewer.tooltip, /workspace owner/i);

  const emptyFromNamedViewer = formatStarter("", "alice@company.com");
  assert.equal(emptyFromNamedViewer.kind, "owner");
  assert.equal(emptyFromNamedViewer.label, "Owner");
});

test("formatStarter distinguishes automated release sprints from human starters", () => {
  const rel = formatStarter("swarm-release", "anis@example.com");
  assert.equal(rel.kind, "automation");
  assert.equal(rel.isCurrentUser, false);
  assert.equal(rel.label, "Release");
  assert.equal(rel.shortLabel, "Release");
  assert.equal(rel.detailLabel, "Automated release");
  assert.equal(rel.initials, "");
  assert.equal(rel.tone, "automation");
  assert.equal(rel.tooltip, "Started automatically by Swarm Release (swarm-release)");

  const upperRel = formatStarter("SWARM-RELEASE", "owner");
  assert.equal(upperRel.kind, "automation");
  assert.equal(upperRel.label, "Release");

  const customAuto = formatStarter("swarm-nightly", "owner");
  assert.equal(customAuto.kind, "automation");
  assert.equal(customAuto.label, "Nightly");
  assert.equal(customAuto.detailLabel, "Automated nightly");
});

test("formatStarter formats teammate logins into readable names, initials, and deterministic non-status tones", () => {
  const alice = formatStarter("alice.smith@company.com", "anis@company.com");
  assert.equal(alice.kind, "person");
  assert.equal(alice.isCurrentUser, false);
  assert.equal(alice.label, "Alice Smith");
  assert.equal(alice.shortLabel, "Alice S.");
  assert.equal(alice.detailLabel, "Alice Smith");
  assert.equal(alice.initials, "AS");
  assert.equal(alice.tooltip, "Started by Alice Smith (alice.smith@company.com)");

  const bob = formatStarter("bob_jones+work@github", "anis@company.com");
  assert.equal(bob.label, "Bob Jones");
  assert.equal(bob.shortLabel, "Bob J.");
  assert.equal(bob.initials, "BJ");
  assert.equal(bob.tooltip, "Started by Bob Jones (bob_jones+work@github)");

  const singleWord = formatStarter("maya@example.com", "anis@example.com");
  assert.equal(singleWord.label, "Maya");
  assert.equal(singleWord.shortLabel, "Maya");
  assert.equal(singleWord.initials, "M");

  const longName = formatStarter("christopher.montgomery@corp.io", "anis@corp.io");
  assert.equal(longName.label, "Christopher M.");
  assert.equal(longName.shortLabel, "Christopher M.");
  assert.equal(longName.detailLabel, "Christopher Montgomery");
  assert.equal(longName.initials, "CM");

  const mixedCase = formatStarter("sam.McDonald@example.com", "anis@example.com");
  assert.equal(mixedCase.detailLabel, "Sam McDonald");
  assert.equal(mixedCase.initials, "SM");

  // Deterministic across repeated calls and case variations
  assert.equal(
    formatStarter("alice.smith@company.com", "anis@company.com").tone,
    formatStarter("ALICE.SMITH@company.com", "anis@company.com").tone
  );
  assert.ok(
    !["amber", "rose", "emerald"].includes(alice.tone),
    `Person avatar tone ${alice.tone} should not collide with status colors`
  );
});

test("matchesStarterSearch matches readable labels, automation terms, and raw accounts", () => {
  assert.equal(matchesStarterSearch("alice", "alice.smith@company.com", "anis@company.com"), true);
  assert.equal(matchesStarterSearch("company.com", "alice.smith@company.com", "anis@company.com"), true);
  assert.equal(matchesStarterSearch("you", "anis@company.com", "anis@company.com"), true);
  assert.equal(matchesStarterSearch("release", "swarm-release", "anis@company.com"), true);
  assert.equal(matchesStarterSearch("automated", "swarm-release", "anis@company.com"), true);
  assert.equal(matchesStarterSearch("owner", "owner", "alice@company.com"), true);
  assert.equal(matchesStarterSearch("bob", "alice.smith@company.com", "anis@company.com"), false);
});
