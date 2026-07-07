using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

namespace GitDeploy.Launcher;

internal static class Program
{
    [DllImport("kernel32.dll")]
    private static extern int GetConsoleProcessList(uint[] processList, uint processCount);

    // Se só existe 1 processo "dono" do console atual, é porque o Windows criou
    // um console novo pra nós — sinal de que fomos abertos por duplo clique
    // (e não a partir de um terminal já existente).
    private static bool IsSoleConsoleOwner()
    {
        try
        {
            var buffer = new uint[16];
            int count = GetConsoleProcessList(buffer, (uint)buffer.Length);
            return count <= 1;
        }
        catch
        {
            return false;
        }
    }

    private static int Main(string[] args)
    {
        try
        {
            Console.OutputEncoding = System.Text.Encoding.UTF8;
            Console.InputEncoding = System.Text.Encoding.UTF8;
        }
        catch
        {
            // ignora se a saída não for um console interativo (ex: redirecionada)
        }

        bool launchedByDoubleClick = args.Length == 0 && IsSoleConsoleOwner();

        int exitCode;
        try
        {
            exitCode = launchedByDoubleClick ? RunInteractiveMenu() : RunCommand(args);
        }
        catch (Exception ex)
        {
            Console.ForegroundColor = ConsoleColor.Red;
            Console.WriteLine();
            Console.WriteLine($"ERRO inesperado: {ex.Message}");
            Console.ResetColor();
            exitCode = 1;
            launchedByDoubleClick = launchedByDoubleClick || IsSoleConsoleOwner();
        }

        if (launchedByDoubleClick)
        {
            Console.WriteLine();
            Console.Write("Pressione Enter para sair...");
            Console.ReadLine();
        }

        return exitCode;
    }

    private static int RunInteractiveMenu()
    {
        string? bash = FindGitBash();
        if (bash is null)
        {
            PrintGitBashMissing();
            return 1;
        }

        while (true)
        {
            Console.WriteLine();
            Console.WriteLine("== git-deploy ==");
            Console.WriteLine("Diretório atual: " + Environment.CurrentDirectory);
            Console.WriteLine();
            Console.WriteLine("  1) Criar perfil de deploy");
            Console.WriteLine("  2) Editar perfil");
            Console.WriteLine("  3) Excluir perfil");
            Console.WriteLine("  4) Listar perfis");
            Console.WriteLine("  5) Mostrar detalhes de um perfil");
            Console.WriteLine("  6) Fazer deploy");
            Console.WriteLine("  7) Rollback (escolher backup)");
            Console.WriteLine("  0) Sair");
            Console.WriteLine();
            Console.Write("Escolha uma opção: ");
            string? choice = Console.ReadLine();

            string exeDir = AppContext.BaseDirectory;
            string profileScript = Path.Combine(exeDir, "profile.sh");
            string deployScript = Path.Combine(exeDir, "deploy.sh");

            switch (choice?.Trim())
            {
                case "1":
                    RunBash(bash, profileScript, new[] { "create" });
                    break;
                case "2":
                    Console.Write("Nome do perfil a editar: ");
                    RunBash(bash, profileScript, new[] { "edit", Console.ReadLine() ?? "" });
                    break;
                case "3":
                    Console.Write("Nome do perfil a excluir: ");
                    RunBash(bash, profileScript, new[] { "delete", Console.ReadLine() ?? "" });
                    break;
                case "4":
                    RunBash(bash, profileScript, new[] { "list" });
                    break;
                case "5":
                    Console.Write("Nome do perfil: ");
                    RunBash(bash, profileScript, new[] { "show", Console.ReadLine() ?? "" });
                    break;
                case "6":
                    RunBash(bash, deployScript, Array.Empty<string>());
                    break;
                case "7":
                    RunBash(bash, deployScript, new[] { "rollback" });
                    break;
                case "0":
                case "":
                case null:
                    return 0;
                default:
                    Console.WriteLine("Opção inválida.");
                    break;
            }
        }
    }

    private static int RunCommand(string[] args)
    {
        string exeDir = AppContext.BaseDirectory;

        string? bash = FindGitBash();
        if (bash is null)
        {
            PrintGitBashMissing();
            return 1;
        }

        if (args.Length == 0)
        {
            PrintUsage();
            return 1;
        }

        string command = args[0];
        string[] rest = args.Length > 1 ? args[1..] : Array.Empty<string>();

        string? script;
        string[] scriptArgs;

        switch (command)
        {
            case "profile":
                script = Path.Combine(exeDir, "profile.sh");
                scriptArgs = rest;
                break;

            case "deploy":
                script = Path.Combine(exeDir, "deploy.sh");
                scriptArgs = rest;
                break;

            case "rollback":
                script = Path.Combine(exeDir, "deploy.sh");
                scriptArgs = Prepend("rollback", rest);
                break;

            case "-h":
            case "--help":
            case "help":
                PrintUsage();
                return 0;

            default:
                Console.Error.WriteLine($"Comando desconhecido: {command}");
                PrintUsage();
                return 1;
        }

        if (!File.Exists(script))
        {
            Console.Error.WriteLine($"ERRO: script não encontrado: {script}");
            Console.Error.WriteLine("Certifique-se de que git-deploy.exe está na mesma pasta que profile.sh e deploy.sh (bin/).");
            return 1;
        }

        return RunBash(bash, script, scriptArgs);
    }

    private static string[] Prepend(string first, string[] rest)
    {
        var result = new string[rest.Length + 1];
        result[0] = first;
        Array.Copy(rest, 0, result, 1, rest.Length);
        return result;
    }

    private static int RunBash(string bashExe, string scriptPath, string[] scriptArgs)
    {
        var psi = new ProcessStartInfo
        {
            FileName = bashExe,
            WorkingDirectory = Environment.CurrentDirectory,
            UseShellExecute = false,
        };

        psi.ArgumentList.Add(ToMsysPath(scriptPath));
        foreach (var a in scriptArgs)
        {
            psi.ArgumentList.Add(a);
        }

        try
        {
            using var proc = Process.Start(psi);
            if (proc is null)
            {
                Console.Error.WriteLine("ERRO: não foi possível iniciar o processo do Git Bash.");
                return 1;
            }
            proc.WaitForExit();
            return proc.ExitCode;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"ERRO ao executar '{scriptPath}': {ex.Message}");
            return 1;
        }
    }

    // Converte "C:\foo\bar.sh" -> "/c/foo/bar.sh" (formato que o MSYS bash entende sem ambiguidade)
    private static string ToMsysPath(string windowsPath)
    {
        string full = Path.GetFullPath(windowsPath);
        if (full.Length >= 2 && full[1] == ':')
        {
            char drive = char.ToLowerInvariant(full[0]);
            string rest = full[2..].Replace('\\', '/');
            return $"/{drive}{rest}";
        }
        return full.Replace('\\', '/');
    }

    private static string? FindGitBash()
    {
        string[] candidates =
        {
            @"C:\Program Files\Git\bin\bash.exe",
            @"C:\Program Files\Git\usr\bin\bash.exe",
            @"C:\Program Files (x86)\Git\bin\bash.exe",
        };

        foreach (var c in candidates)
        {
            if (File.Exists(c)) return c;
        }

        // procura no PATH
        string? pathEnv = Environment.GetEnvironmentVariable("PATH");
        if (pathEnv is not null)
        {
            foreach (var dir in pathEnv.Split(Path.PathSeparator))
            {
                try
                {
                    string candidate = Path.Combine(dir, "bash.exe");
                    if (File.Exists(candidate) && candidate.Contains("Git", StringComparison.OrdinalIgnoreCase))
                    {
                        return candidate;
                    }
                }
                catch
                {
                    // ignora entradas de PATH inválidas
                }
            }
        }

        return null;
    }

    private static void PrintGitBashMissing()
    {
        Console.Error.WriteLine("ERRO: Git Bash não encontrado.");
        Console.Error.WriteLine("Instale o Git for Windows: https://git-scm.com/download/win");
        Console.Error.WriteLine("(git-deploy.exe depende do bash.exe que vem junto com o Git for Windows)");
    }

    private static void PrintUsage()
    {
        Console.WriteLine("""
        git-deploy — deploy de repositórios git --bare com backup e rollback

        Uso:
          git-deploy profile create              Cria um novo perfil de deploy (interativo)
          git-deploy profile edit <nome>          Edita um perfil existente
          git-deploy profile delete <nome>        Remove um perfil
          git-deploy profile list                 Lista os perfis cadastrados
          git-deploy profile show <nome>          Mostra os detalhes de um perfil

          git-deploy deploy [<perfil>]            Faz deploy (pede pra escolher o perfil se omitido)
          git-deploy rollback [<perfil>]           Rollback interativo (você escolhe o backup)

        Rode 'git-deploy deploy' de dentro do repositório git que você quer publicar.

        Dica: dando duplo clique no .exe (sem argumentos) abre um menu interativo.
        """);
    }
}
