// The noreturn extension: starts noreturn_lsp.py for .noreturn files.
const fs = require("fs");
const path = require("path");
const vscode = require("vscode");
const { LanguageClient } = require("vscode-languageclient/node");

let client;

// The server: the serverPath setting, or noreturn_lsp.py at the root of an
// open folder, or in the repository this extension is in, when it runs from there.
function findServer(settings) {
  const configured = settings.get("serverPath");
  if (configured) return configured;
  const candidates = (vscode.workspace.workspaceFolders || [])
    .map((folder) => path.join(folder.uri.fsPath, "noreturn_lsp.py"))
    .concat([path.join(__dirname, "..", "..", "noreturn_lsp.py")]);
  return candidates.find((candidate) => fs.existsSync(candidate));
}

function activate(context) {
  const settings = vscode.workspace.getConfiguration("noreturn");
  const server = findServer(settings);
  if (!server) {
    vscode.window.showErrorMessage(
      "noreturn: no noreturn_lsp.py in the open folders. Open the noreturn repository, or set noreturn.serverPath."
    );
    return;
  }
  const libraryArgs = settings.get("libraryDirs").flatMap((dir) => ["-I", dir]);
  const command = { command: settings.get("python"), args: [server, ...libraryArgs] };
  client = new LanguageClient(
    "noreturn",
    "noreturn",
    { run: command, debug: command },
    { documentSelector: [{ scheme: "file", language: "noreturn" }] }
  );
  context.subscriptions.push(client);
  return client.start();
}

function deactivate() {
  return client && client.stop();
}

module.exports = { activate, deactivate };
