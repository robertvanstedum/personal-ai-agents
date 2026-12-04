-- Additive authority metadata only: grants/receipts remain the work/effect owners.
CREATE TABLE IF NOT EXISTS guild.mc_installations (
 installation text NOT NULL, environment text NOT NULL CHECK(environment IN ('dev','prod')),
 restore_epoch uuid NOT NULL, active boolean NOT NULL DEFAULT false,
 PRIMARY KEY(installation,environment)
);
CREATE TABLE IF NOT EXISTS guild.mc_installation_epochs (
 installation text NOT NULL, environment text NOT NULL, restore_epoch uuid NOT NULL,
 PRIMARY KEY(installation,environment,restore_epoch),
 FOREIGN KEY(installation,environment) REFERENCES guild.mc_installations
);
CREATE TABLE IF NOT EXISTS guild.mc_grant_epochs (
 grant_id uuid PRIMARY KEY REFERENCES guild.mc_action_grants(grant_id),
 installation text NOT NULL, environment text NOT NULL, restore_epoch uuid NOT NULL,
 FOREIGN KEY(installation,environment,restore_epoch) REFERENCES guild.mc_installation_epochs
);
