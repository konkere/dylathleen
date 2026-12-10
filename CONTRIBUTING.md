# How can I contribute?
Well, you can...
* Report bugs
* Add improvements
* Fix bugs
* Add new translations or fix the current ones

# Reporting bugs
The best means of reporting bugs is by following these basic guidelines:

* First describe in the title of the issue tracker what's gone wrong.
* In the body, explain a basic synopsis of what exactly happens, explain how you got the bug one step at a time. If you're including script output, make sure you run the script with the verbose flag `--logs`.
* Explain what you had expected to occur, and what really occurred.
* Optionally, if you want, if you're a programmer, you can try to issue a pull request yourself that fixes the issue.

# Adding improvements
The way to go here is to ask yourself if the improvement would be useful for more than just a singular person, if it's for a certain use case then sure!

* In any pull request, explain thoroughly what changes you made
* Explain why you think these changes could be useful
* If it fixes a bug, be sure to link to the issue itself.
* Follow the [PEP 8](https://www.python.org/dev/peps/pep-0008/) code style to keep the code consistent.

# Adding a new translation
* To add a new translation, you will have to create a file in each directory listed below named as the first two letters of the language in the ISO format (e.g: for 'english' would be 'en'):
- `dylathleen/view/resources/locale`
- `dylathleen/gems/appimage/resources/locale`
- `dylathleen/gems/flatpak/resources/locale`
- `dylathleen/gems/snap/resources/locale`

# Publishing DEBs to Cloudsmith

Publish a stable GitHub Release from a tag that contains the Cloudsmith workflow. Attach the DEB from the successful CI run before publishing the release. GitHub sends `release.published` to **Publish DEB to Cloudsmith**. The workflow checks the release state, tag, DEB metadata and GitHub asset SHA-256, then publishes one copy to `any-distro/any-version` and compares the public download byte for byte. Drafts, prereleases and candidate builds stay outside this path.

Automatic and manual runs share the same publication queue. A Cloudsmith error fails the publication job in GitHub Actions. The GitHub Release remains available.

To recover or publish an older stable release, open **Actions → Publish DEB to Cloudsmith → Run workflow** on `main`. Enter the release tag and an older stable tag for the APT upgrade test. Leave `publish` unchecked to verify the assets and signed APT indexes. Check it to publish or verify an existing copy, and run the five-system APT installation and upgrade checks. The workflow skips the upload when the stored SHA-256 matches and fails if the same version has different contents.

If GitHub Release creation moves into a workflow that uses `GITHUB_TOKEN`, add a successful post-release step that explicitly dispatches this workflow with that token, `actions: write` permission, and the same manual inputs with `publish=true`. GitHub suppresses workflow runs from release events produced by `GITHUB_TOKEN` and permits explicit dispatches. [GitHub Actions trigger rules](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow#triggering-a-workflow-from-a-workflow)
