/* One small program under three names. The first two are in ../bin, which the layer puts first on every child's PATH:
 *
 *   pwsh.exe   Codex on Windows runs each command as  pwsh [-NoProfile] -Command "<command>"  and takes the first pwsh on
 *              PATH. This one gives the command to the bundled bash (see ../pwsh.py).
 *   hcb.exe    the robots' command line:  python.exe -X utf8 -P -m bizbuilder.hcb <arguments>
 *   bash.exe   in ../dsh, on DSH's PATH only: DSH runs  bash -c "<command>"  with quotes as Windows programs read them,
 *              which the bundled bash reads in another way (../shell.py). It takes its folder off PATH again.
 *
 * What it starts lies in a job that ends with this process when this process is killed, and goes on (a `nohup ... &`)
 * when it ends by itself. It gets our stdin, stdout and stderr and no other handle: Codex leaves its own output pipe open
 * to its children, and a program left running in the background would keep that pipe, and so the robot's run, open.
 * No window is opened, and no other DLL than the system's is needed.
 *
 * python.exe is the one in a folder above this file, bash is $HCB_BASH, else git\usr\bin\bash.exe in a folder above. The
 * command goes to bash in a variable: its runtime cuts an argument after 8,186 characters (../shell.py). */
#ifndef UNICODE
#define UNICODE
#endif

#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0A00
#include <windows.h>

#define MAX_LINE 32768
static wchar_t here[MAX_LINE], program[MAX_LINE], line[MAX_LINE], text[MAX_LINE];
static const wchar_t UTF8_LINE[] = L"try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}";

static int fail(const wchar_t *words) {
    HANDLE err = GetStdHandle(STD_ERROR_HANDLE);
    char out[2048];
    DWORD wrote;
    int n = WideCharToMultiByte(CP_UTF8, 0, words, -1, out, sizeof out - 1, NULL, NULL);
    if (n > 0) { out[n - 1] = '\n'; WriteFile(err, out, n, &wrote, NULL); }
    return 127;
}

/* The end of the first argument of a command line, as Windows programs read it. */
static const wchar_t *after_program(const wchar_t *p) {
    if (*p == L'"') {
        p++;
        while (*p && *p != L'"') p++;
        if (*p) p++;
    } else {
        while (*p && *p != L' ' && *p != L'\t') p++;
    }
    while (*p == L' ' || *p == L'\t') p++;
    return p;
}

/* One argument from `p` into `out` with the usual rules for quotes and backslashes; what follows it. */
static const wchar_t *argument(const wchar_t *p, wchar_t *out) {
    int quoted = 0;
    while (*p) {
        int slashes = 0;
        while (*p == L'\\') { slashes++; p++; }
        if (*p == L'"') {
            for (int i = 0; i < slashes / 2; i++) *out++ = L'\\';
            if (slashes % 2) *out++ = L'"';
            else if (quoted && p[1] == L'"') { *out++ = L'"'; p++; }
            else quoted = !quoted;
            p++;
            continue;
        }
        while (slashes--) *out++ = L'\\';
        if (!*p || (!quoted && (*p == L' ' || *p == L'\t'))) break;
        *out++ = *p++;
    }
    *out = 0;
    while (*p == L' ' || *p == L'\t') p++;
    return p;
}

static int exists(const wchar_t *path) {
    DWORD a = GetFileAttributesW(path);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

/* `name` in this program's folder or the nearest one above that has it, into `program`. */
static int find(const wchar_t *name) {
    int n = lstrlenW(here);
    lstrcpyW(program, here);
    while (n > 0) {
        if (n + lstrlenW(name) < MAX_LINE) {
            lstrcpyW(program + n, name);
            if (exists(program)) return 1;
        }
        for (n--; n > 0 && program[n - 1] != L'\\' && program[n - 1] != L'/'; n--)
            ;
    }
    return 0;
}

static BOOL WINAPI stay(DWORD what) { (void)what; return TRUE; }   /* Ctrl+C is for the program we started */

static int run(DWORD wait) {
    static STARTUPINFOEXW si;                                    /* static: all zero, and no memset to link */
    static PROCESS_INFORMATION pi;
    static JOBOBJECT_EXTENDED_LIMIT_INFORMATION limit;
    static _Alignas(16) unsigned char attributes[256];
    HANDLE all[3] = {GetStdHandle(STD_INPUT_HANDLE), GetStdHandle(STD_OUTPUT_HANDLE), GetStdHandle(STD_ERROR_HANDLE)}, pass[3];
    DWORD code = 1, consoles[1], n = 0;
    SIZE_T size = sizeof attributes;
    si.StartupInfo.cb = sizeof si;
    si.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    si.StartupInfo.hStdInput = all[0];
    si.StartupInfo.hStdOutput = all[1];
    si.StartupInfo.hStdError = all[2];
    for (int i = 0; i < 3; i++) {                                /* each handle once: Windows refuses a list with doubles */
        int seen = !all[i] || all[i] == INVALID_HANDLE_VALUE;
        for (DWORD k = 0; k < n; k++) seen |= pass[k] == all[i];
        if (!seen && SetHandleInformation(all[i], HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT)) pass[n++] = all[i];
    }
    si.lpAttributeList = (LPPROC_THREAD_ATTRIBUTE_LIST)attributes;
    if (!InitializeProcThreadAttributeList(si.lpAttributeList, 1, 0, &size) ||
        (n && !UpdateProcThreadAttribute(si.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, pass, n * sizeof(HANDLE),
                                         NULL, NULL)))
        return fail(L"Business Builder's own shell could not hand over its input and output.");
    HANDLE job = CreateJobObjectW(NULL, NULL);
    limit.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (job) SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limit, sizeof limit);
    DWORD flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT;
    if (!GetConsoleProcessList(consoles, 1)) flags |= CREATE_NO_WINDOW;
    SetConsoleCtrlHandler(stay, TRUE);
    if (!CreateProcessW(program, line, NULL, NULL, n > 0, flags, NULL, NULL, &si.StartupInfo, &pi)) {
        lstrcpyW(text, L"Business Builder cannot start ");
        lstrcatW(text, program);
        lstrcatW(text, L". Install the app again, or look if a virus scanner removed it.");
        return fail(text);
    }
    if (job) AssignProcessToJobObject(job, pi.hProcess);
    if (wait) Sleep(wait);
    ResumeThread(pi.hThread);
    WaitForSingleObject(pi.hProcess, INFINITE);
    GetExitCodeProcess(pi.hProcess, &code);
    limit.BasicLimitInformation.LimitFlags = 0;
    if (job) SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limit, sizeof limit);
    if ((code & 0xFFFF0000u) == 0xC0DE0000u) code = 128 + (code & 0xFFFF);      /* ended by a signal: as a shell says it */
    else if (code >= 0x100 && code <= 0x1F00 && !(code & 0xFF)) code = 128 + (code >> 8);
    return (int)code;
}

/* Our own folder out of PATH: what the command starts finds the real bash. */
static void leave_path(void) {
    static wchar_t path[MAX_LINE], out[MAX_LINE];
    int own = lstrlenW(here) - 1, n = 0;
    if (!GetEnvironmentVariableW(L"PATH", path, MAX_LINE)) return;
    for (const wchar_t *p = path; *p;) {
        int len = 0;
        while (p[len] && p[len] != L';') len++;
        int bare = len && (p[len - 1] == L'\\' || p[len - 1] == L'/') ? len - 1 : len;
        if (CompareStringOrdinal(p, bare, here, own, TRUE) != CSTR_EQUAL) {
            if (n) out[n++] = L';';
            for (int i = 0; i < len; i++) out[n++] = p[i];
        }
        p += len;
        if (*p) p++;
    }
    SetEnvironmentVariableW(L"PATH", out);
}

static int shell(const wchar_t *p, DWORD wait) {
    static wchar_t word[MAX_LINE];
    int found = 0;
    while (*p) {
        p = argument(p, word);
        if (!lstrcmpiW(word, L"-Command") || !lstrcmpiW(word, L"-c")) { argument(p, text); found = 1; break; }
        if (word[0] != L'-') break;
    }
    if (!found) return fail(L"This is Business Builder's own shell for its robots. It takes -Command <command> or -c <command> only.");
    wchar_t *cmd = text;
    int n = lstrlenW(UTF8_LINE);
    if (CompareStringOrdinal(cmd, lstrlenW(cmd) < n ? lstrlenW(cmd) : n, UTF8_LINE, n, FALSE) == CSTR_EQUAL) {
        cmd += n;
        while (*cmd == L'\r' || *cmd == L'\n') cmd++;
    }
    if ((!GetEnvironmentVariableW(L"HCB_BASH", program, MAX_LINE) || !exists(program)) &&
        !find(L"git\\usr\\bin\\bash.exe"))
        return fail(L"Business Builder's own bash is missing. Install the app again.");
    SetEnvironmentVariableW(L"HCB_SHELL", cmd);
    lstrcpyW(line, L"bash -c \"eval \\\"unset HCB_SHELL;$HCB_SHELL\\\"\"");
    /* `wait`: Codex begins to listen for its events (what the member sees; the model gets all) a moment after the start, and on
     * Windows misses what was printed before: with no wait 10 commands of 14, with 40 ms 5, with 120 ms none. */
    return run(wait);
}

static int hcb(const wchar_t *p) {
    if (!find(L"python.exe")) return fail(L"hcb: Business Builder's own Python is missing. Install the app again.");
    if (lstrlenW(program) + lstrlenW(p) + 40 > MAX_LINE) return fail(L"hcb: the command is too long for Windows.");
    lstrcpyW(line, L"\"");
    lstrcatW(line, program);
    lstrcatW(line, L"\" -X utf8 -P -m bizbuilder.hcb ");         /* -P: a robot's own signal.py is not Python's */
    lstrcatW(line, p);
    return run(0);
}

void __stdcall start(void) {
    const wchar_t *rest = after_program(GetCommandLineW());
    DWORD n = GetModuleFileNameW(NULL, here, MAX_LINE);
    wchar_t *name = here + n;
    while (name > here && name[-1] != L'\\' && name[-1] != L'/') name--;
    int is_pwsh = !lstrcmpiW(name, L"pwsh.exe"), is_bash = !lstrcmpiW(name, L"bash.exe");
    *name = 0;
    if (is_bash) leave_path();
    ExitProcess((UINT)(is_pwsh ? shell(rest, 120) : is_bash ? shell(rest, 0) : hcb(rest)));
}
