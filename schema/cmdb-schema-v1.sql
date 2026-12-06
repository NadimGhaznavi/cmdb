-- Adopted CWM classes and associations, followed by application-specific tables.
CREATE TABLE IF NOT EXISTS ModelElement (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NULL,
    namespace BIGINT UNSIGNED NULL,
    UNIQUE KEY ModelElement_id_namespace_uq (id, namespace)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS Namespace (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    CONSTRAINT Namespace_ModelElement_fk FOREIGN KEY (id) REFERENCES ModelElement (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS Package (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    CONSTRAINT Package_Namespace_fk FOREIGN KEY (id) REFERENCES Namespace (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS Catalog (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    CONSTRAINT Catalog_Package_fk FOREIGN KEY (id) REFERENCES Package (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `Schema` (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    CONSTRAINT Schema_Package_fk FOREIGN KEY (id) REFERENCES Package (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS TaggedValue (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    tag VARCHAR(255) NOT NULL,
    value LONGTEXT NOT NULL,
    modelElement BIGINT UNSIGNED NULL,
    UNIQUE KEY TaggedValue_modelElement_tag_uq (modelElement, tag),
    CONSTRAINT TaggedValue_ModelElement_fk FOREIGN KEY (modelElement) REFERENCES ModelElement (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Complete the parent reference after both tables exist. This is not a data migration.
ALTER TABLE ModelElement
    ADD FOREIGN KEY IF NOT EXISTS ModelElement_namespace_fk (namespace) REFERENCES Namespace (id);

CREATE TABLE IF NOT EXISTS Machine (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    ipAddress VARCHAR(45) NOT NULL,
    hostName VARCHAR(255) NULL,
    macAddress VARCHAR(17) NULL,
    site VARCHAR(255) NULL,
    createdOn TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updatedOn TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY Machine_ipAddress_uq (ipAddress),
    CONSTRAINT Machine_Namespace_fk FOREIGN KEY (id) REFERENCES Namespace (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS SoftwareSystem (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    type VARCHAR(255) NULL,
    subtype VARCHAR(255) NULL,
    supplier VARCHAR(255) NULL,
    version VARCHAR(255) NULL,
    CONSTRAINT SoftwareSystem_Package_fk FOREIGN KEY (id) REFERENCES Package (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS Component (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    CONSTRAINT Component_Namespace_fk FOREIGN KEY (id) REFERENCES Namespace (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS DeployedComponent (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    pathname TEXT NOT NULL,
    machine BIGINT UNSIGNED NOT NULL,
    component BIGINT UNSIGNED NOT NULL,
    CONSTRAINT DeployedComponent_Package_fk FOREIGN KEY (id) REFERENCES Package (id),
    -- The explicit machine reference must equal the inherited owner.
    CONSTRAINT DeployedComponent_owner_fk
        FOREIGN KEY (id, machine) REFERENCES ModelElement (id, namespace),
    CONSTRAINT DeployedComponent_machine_fk FOREIGN KEY (machine) REFERENCES Machine (id),
    CONSTRAINT DeployedComponent_component_fk FOREIGN KEY (component) REFERENCES Component (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS DataManager (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    CONSTRAINT DataManager_DeployedComponent_fk FOREIGN KEY (id) REFERENCES DeployedComponent (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- The CWM DataManagerDataPackage association preserves both many-valued ends.
CREATE TABLE IF NOT EXISTS DataManagerDataPackage (
    dataManager BIGINT UNSIGNED NOT NULL,
    dataPackage BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (dataManager, dataPackage),
    CONSTRAINT DataManagerDataPackage_manager_fk FOREIGN KEY (dataManager) REFERENCES DataManager (id),
    CONSTRAINT DataManagerDataPackage_package_fk FOREIGN KEY (dataPackage) REFERENCES Package (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS DataProvider (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    CONSTRAINT DataProvider_DataManager_fk FOREIGN KEY (id) REFERENCES DataManager (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS ProviderConnection (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    dataProvider BIGINT UNSIGNED NOT NULL,
    dataManager BIGINT UNSIGNED NOT NULL,
    UNIQUE KEY ProviderConnection_id_owner_uq (id, dataProvider),
    CONSTRAINT ProviderConnection_ModelElement_fk FOREIGN KEY (id) REFERENCES ModelElement (id),
    CONSTRAINT ProviderConnection_owner_fk FOREIGN KEY (id, dataProvider) REFERENCES ModelElement (id, namespace),
    CONSTRAINT ProviderConnection_provider_fk FOREIGN KEY (dataProvider) REFERENCES DataProvider (id),
    CONSTRAINT ProviderConnection_manager_fk FOREIGN KEY (dataManager) REFERENCES DataManager (id),
    CONSTRAINT ProviderConnection_self_ck CHECK (dataProvider <> dataManager)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS DeployedComponentsUsage (
    usingComponents BIGINT UNSIGNED NOT NULL,
    usedComponents BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (usingComponents, usedComponents),
    CONSTRAINT DeployedComponentsUsage_using_fk FOREIGN KEY (usingComponents) REFERENCES DeployedComponent (id),
    CONSTRAINT DeployedComponentsUsage_used_fk FOREIGN KEY (usedComponents) REFERENCES DeployedComponent (id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Application policy referencing inventory, not a CWM class or subclass.
CREATE TABLE IF NOT EXISTS BackupSchedule (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    modelElement BIGINT UNSIGNED NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    expression VARCHAR(255) NOT NULL DEFAULT '0 12 * * *',
    retention VARCHAR(16) NOT NULL DEFAULT '1-week',
    UNIQUE KEY BackupSchedule_modelElement_uq (modelElement),
    CONSTRAINT BackupSchedule_ModelElement_fk FOREIGN KEY (modelElement) REFERENCES ModelElement (id),
    CONSTRAINT BackupSchedule_enabled_ck CHECK (enabled IN (0, 1)),
    CONSTRAINT BackupSchedule_retention_ck CHECK (BINARY retention IN ('1-week', '2-weeks', '1-month', 'forever'))
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Application-owned source snapshots and outcomes outlive inventory and schedules.
CREATE TABLE IF NOT EXISTS Backup (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    modelElement BIGINT UNSIGNED NULL,
    kind VARCHAR(16) NOT NULL,
    hostName VARCHAR(255) NULL,
    ipAddress VARCHAR(45) NOT NULL,
    macAddress VARCHAR(17) NULL,
    environment VARCHAR(255) NULL,
    site VARCHAR(255) NULL,
    databaseName VARCHAR(255) NULL,
    applicationName VARCHAR(255) NULL,
    componentName VARCHAR(255) NULL,
    sourcePathname TEXT NOT NULL,
    sourcePaths LONGTEXT NULL,
    softwareName VARCHAR(255) NULL,
    softwareVersion VARCHAR(255) NULL,
    startedOn DATETIME(6) NOT NULL,
    completedOn DATETIME(6) NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'running',
    pathname TEXT NULL,
    sizeBytes BIGINT UNSIGNED NULL,
    checksum VARCHAR(64) NULL,
    error TEXT NULL,
    KEY Backup_latest_success_idx (modelElement, status, completedOn),
    CONSTRAINT Backup_ModelElement_fk FOREIGN KEY (modelElement) REFERENCES ModelElement (id) ON DELETE SET NULL,
    CONSTRAINT Backup_kind_ck CHECK (BINARY kind IN ('database', 'directory')),
    CONSTRAINT Backup_paths_ck CHECK (sourcePaths IS NULL OR
        (JSON_VALID(sourcePaths) AND JSON_TYPE(sourcePaths)='ARRAY' AND JSON_LENGTH(sourcePaths)>0)),
    CONSTRAINT Backup_source_ck CHECK (
        CHAR_LENGTH(ipAddress) > 0 AND CHAR_LENGTH(sourcePathname) > 0 AND
        ((kind = 'database' AND databaseName IS NOT NULL AND CHAR_LENGTH(databaseName) > 0) OR
         (kind = 'directory' AND componentName IS NOT NULL AND CHAR_LENGTH(componentName) > 0))),
    CONSTRAINT Backup_status_ck CHECK (BINARY status IN ('running', 'succeeded', 'failed')),
    CONSTRAINT Backup_completion_ck CHECK (
        (status = 'running' AND completedOn IS NULL) OR
        (status IN ('succeeded', 'failed') AND completedOn IS NOT NULL AND completedOn >= startedOn)),
    CONSTRAINT Backup_checksum_ck CHECK (
        checksum IS NULL OR (CHAR_LENGTH(checksum) = 64 AND checksum NOT REGEXP BINARY '[^0-9a-f]')),
    CONSTRAINT Backup_result_ck CHECK (
        (status = 'succeeded' AND pathname IS NOT NULL AND CHAR_LENGTH(pathname) > 0
         AND sizeBytes IS NOT NULL AND checksum IS NOT NULL AND error IS NULL) OR
        (status IN ('running', 'failed') AND sizeBytes IS NULL AND checksum IS NULL)),
    CONSTRAINT Backup_error_ck CHECK (status = 'failed' OR error IS NULL)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS Patch (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    machine BIGINT UNSIGNED NOT NULL,
    patchType VARCHAR(16) NOT NULL,
    address VARCHAR(45) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    createdOn DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    startedOn DATETIME(6) NULL,
    rebootOn DATETIME(6) NULL,
    completedOn DATETIME(6) NULL,
    bootId CHAR(36) NULL,
    error TEXT NULL,
    KEY Patch_queue_idx (status, id),
    CONSTRAINT Patch_Machine_fk FOREIGN KEY (machine) REFERENCES Machine (id),
    CONSTRAINT Patch_type_ck CHECK (BINARY patchType IN ('kernel','other')),
    CONSTRAINT Patch_status_ck CHECK (BINARY status IN ('queued','patching','rebooting','succeeded','failed')),
    CONSTRAINT Patch_completion_ck CHECK (
        (status IN ('queued','patching','rebooting') AND completedOn IS NULL) OR
        (status IN ('succeeded','failed') AND completedOn IS NOT NULL)),
    CONSTRAINT Patch_reboot_ck CHECK ((patchType='other' AND rebootOn IS NULL AND status<>'rebooting') OR
        (patchType='kernel' AND (status NOT IN ('rebooting','succeeded') OR
        (startedOn IS NOT NULL AND rebootOn IS NOT NULL AND bootId IS NOT NULL)))),
    CONSTRAINT Patch_success_ck CHECK (status<>'succeeded' OR
        (startedOn IS NOT NULL AND bootId IS NOT NULL)),
    CONSTRAINT Patch_error_ck CHECK ((status='failed' AND error IS NOT NULL) OR
        (status<>'failed' AND error IS NULL))
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS PatchSchedule (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    machine BIGINT UNSIGNED NOT NULL,
    patchType VARCHAR(16) NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    expression VARCHAR(255) NOT NULL DEFAULT '',
    UNIQUE KEY PatchSchedule_machine_type_uq (machine, patchType),
    CONSTRAINT PatchSchedule_Machine_fk FOREIGN KEY (machine) REFERENCES Machine (id),
    CONSTRAINT PatchSchedule_type_ck CHECK (BINARY patchType IN ('kernel','other')),
    CONSTRAINT PatchSchedule_enabled_ck CHECK (enabled IN (0,1)),
    CONSTRAINT PatchSchedule_expression_ck CHECK (enabled=0 OR CHAR_LENGTH(expression)>0)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Application policy for the configured network, not a CWM class.
CREATE TABLE IF NOT EXISTS DiscoverySchedule (
    id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    expression VARCHAR(255) NOT NULL DEFAULT '*/5 * * * *',
    CONSTRAINT DiscoverySchedule_singleton_ck CHECK (id=1),
    CONSTRAINT DiscoverySchedule_enabled_ck CHECK (enabled IN (0,1)),
    CONSTRAINT DiscoverySchedule_expression_ck CHECK (CHAR_LENGTH(expression)>0)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
