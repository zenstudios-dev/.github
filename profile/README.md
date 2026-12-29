# Zen Studios

**Zen Studios** is an independent, free and open-source Minecraft plugin development organization focused on clean architecture, performance, and native **Paper, Purpur, and Folia** compatibility.

All Zen Studios plugins are built in Java using Gradle Kotlin DSL, share foundational infrastructure through **ZenLib**, and target **Minecraft 1.21 – 26.4.1** (wherever published server builds exist).

---

## Plugin Ecosystem

### Shared Infrastructure

| Repository | Description | Status | License |
|---|---|---|---|
| [ZenLib](https://github.com/zenstudios-dev/ZenLib) | Shared infrastructure and developer API for the Zen Studios Minecraft plugin ecosystem. | Phase 1 Core Verified (Paper 1.21–26.4.1, Purpur 26.4.1, Folia 26.3) | LGPL-3.0 |

### Active & Existing Plugins

| Repository | Description | Status | License |
|---|---|---|---|
| [ZenRTP](https://github.com/zenstudios-dev/ZenRTP) | A performant, configurable, and safe random teleportation plugin. | Native Paper/Folia Alpha (`v1.2.0-alpha.1+mc1.21-26.3`; ZenLib rewrite planned) | MIT |
| [ZenTPA](https://github.com/zenstudios-dev/ZenTPA) | A modern, configurable teleportation request system. | Native Paper/Folia Alpha (`v1.1.0-alpha.1+mc1.21-26.3`; ZenLib migration planned) | MIT |

### Foundation-Stage Plugins (In Development)

| Repository | Description | Status | License |
|---|---|---|---|
| [Ascension](https://github.com/zenstudios-dev/Ascension) | An advanced and extensible RPG framework for Minecraft servers. | Phase 0 Foundation | GPL-3.0 |
| [ZenBounties](https://github.com/zenstudios-dev/ZenBounties) | A customizable player bounty and reward management system. | Phase 0 Foundation | GPL-3.0 |
| [ZenChat](https://github.com/zenstudios-dev/ZenChat) | A modern chat formatting, management, and player presentation plugin. | Phase 0 Foundation | GPL-3.0 |
| [ZenGraves](https://github.com/zenstudios-dev/ZenGraves) | A persistent and customizable death inventory recovery system. | Phase 0 Foundation | GPL-3.0 |
| [ZenGUI](https://github.com/zenstudios-dev/ZenGUI) | An in-game and web-based Minecraft inventory GUI creation platform. | Phase 0 Foundation | GPL-3.0 |
| [ZenSecurity](https://github.com/zenstudios-dev/ZenSecurity) | A comprehensive Minecraft server security, auditing, and monitoring platform. | Phase 0 Foundation | GPL-3.0 |
| [ZenVaults](https://github.com/zenstudios-dev/ZenVaults) | A persistent and customizable personal player vault system. | Phase 0 Foundation | GPL-3.0 |
| [ZenVeinMine](https://github.com/zenstudios-dev/ZenVeinMine) | A lightweight, performant, and highly configurable vein mining plugin. | Phase 0 Foundation | GPL-3.0 |

---

## Engineering Principles

- **Free & Open Source:** No premium paywalls, no licensing servers, no obfuscation.
- **Native Paper & Folia First:** Built against public Paper and Adventure APIs without NMS internals; Folia compatibility is declared only after live verification.
- **Universal JARs:** Single Java 21 bytecode JAR per plugin where practical, tested across representative server builds rather than split by minor version.
- **Honest Compatibility:** Verified server support is clearly separated from intended or experimental support.

## Contributing & Security

- Read our shared [Contributing Guidelines](https://github.com/zenstudios-dev/.github/blob/main/CONTRIBUTING.md) and [Release & CI/CD Documentation](https://github.com/zenstudios-dev/.github/blob/main/docs/RELEASE_AND_CICD.md).
- Report security vulnerabilities responsibly via our [Security Policy](https://github.com/zenstudios-dev/.github/blob/main/SECURITY.md).
