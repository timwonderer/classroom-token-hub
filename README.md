![Classroom Token Hub banner](github-pages/assets/CTH_horizontal_header_logo.png)

# Classroom Token Hub (CTH)

Classroom Token Hub is a classroom economy built and maintained by a high school teacher.
Students earn tokens for work, manage simulated bank accounts, pay rent, and shop in a class store.
Teachers set up and run each class as its own economy. The application uses Flask, SQLAlchemy, and PostgreSQL.

| Looking for | Start here |
| --- | --- |
| Use the hosted app | [Open Classroom Token Hub](https://app.classroomtokenhub.com) |
| Set up or use a class | [Teacher and student guides](https://app.classroomtokenhub.com/docs/) |
| Understand or develop the software | [Project documentation](https://classroomtokenhub.com/docs/) |
| Review the app for a school or district | [District information](https://classroomtokenhub.com/district.html) · [Privacy and data handling](https://classroomtokenhub.com/privacy.html) |
| Report a service problem | [System status](https://status.classroomtokenhub.com) · [Accessibility help](ACCESSIBILITY.md) |

## Releases and self-hosting

See [GitHub releases](https://github.com/timwonderer/classroom-token-hub/releases),
the [changelog](CHANGELOG.md), and [recorded deployments](docs/ops/audits/).
For self-hosting, start with the [handbook](https://classroomtokenhub.com/docs/self-hosting/)
and review the [release compatibility matrix](docs/self-hosting/upgrades.md#release-compatibility-matrix)
before upgrading or rolling back.

> [!CAUTION]
> **Guided self-hosting installation is suspended.** Releases v2.5.0 through v2.7.2
> have a known class-isolation vulnerability. Operators of affected releases should
> take their installations offline and read the [security notices](docs/self-hosting/upgrades.md#security-notices).
> Wait for an unaffected, validated release before following the guided installation.

**Supported fresh-install release:** [v2.7.0](https://github.com/timwonderer/classroom-token-hub/releases/tag/v2.7.0) is the last validated fresh-install baseline and is affected by the warning above.

**Recommended release for running installations:** [v2.9.2](https://github.com/timwonderer/classroom-token-hub/releases/tag/v2.9.2). Follow the [upgrade notes](docs/self-hosting/upgrades.md#upgrading-to-v292) for its forward-only migrations and validation limits. It fixes two security problems present in v2.5.0 to v2.9.1: a class could be deleted without proof that the teacher was present, and the economy price checker accepted another class’s internal id. See the [security notices](docs/self-hosting/upgrades.md#security-notices).

## Contributing and support

- The [contributing guide](CONTRIBUTING.md#getting-started) covers local setup, tests, and pull requests against `main`.
- Students can report classroom issues to their teacher through **Help & Support**. Teachers can contact platform support through the app. If you cannot use in-app support, email [support@classroomtokenhub.com](mailto:support@classroomtokenhub.com).
- Use [GitHub Issues](https://github.com/timwonderer/classroom-token-hub/issues) for project bugs and proposals. Follow the [private reporting process](SECURITY.md) for security vulnerabilities.

## License

[PolyForm Noncommercial 1.0.0](LICENSE). See the [Commercial Use Policy](docs/user-guides/legal/commercial.md)
for the status of the separate commercial-services proposal and the [third-party notices](docs/user-guides/legal/third-party-notices.md)
for dependencies and assets.
