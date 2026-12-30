- **server (app deployment verbs by slug)**: the deployment verbs (versions, where, log, publish,
  disable, unpublish and the review verbs) read an app named by its slug alone
  (`rocketride app versions clock`, or the slug the CLI sends for a local app) as your own
  `<developerId>.<slug>`, the name the upload stored; an organization without a developer id is
  unchanged. `rocketride app deploy --publish` in an app workspace no longer fails with
  "Version 1 of <slug> not found" after the upload, and those verbs answer the same inside the
  workspace and outside it.
