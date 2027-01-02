// Used by generate_oracle.py in a temporary copy of Go's internal/cli package.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/term-llm/term-llm/internal/cli"
)

func tree() *cli.Command {
	root := &cli.Command{Use: "term-llm", Short: "Toolkit", Long: "CLI oracle toolkit.\n\n", Version: "1.2.3"}
	root.AddGroup(&cli.Group{ID: "core", Title: "Core Commands:"}, &cli.Group{ID: "ops", Title: "Operations:"})
	root.PersistentFlags().BoolP("stats", "s", false, "show stats")
	root.PersistentFlags().StringP("profile", "p", "daily", "global profile")
	root.PersistentFlags().String("session-db", "", "session database")

	ask := &cli.Command{Use: "ask <prompt>", Short: "Ask model", GroupID: "core", Aliases: []string{"a", "question"}, Example: "  term-llm ask hello\n\n", Args: cli.ExactArgs(1)}
	ask.Run = func(cmd *cli.Command, args []string) {
		fs := cmd.Flags()
		fmt.Fprintf(cmd.OutOrStdout(), "args=%q provider=%s profile=%s stats=%s dash=%d\n", strings.Join(args, " "), fs.Lookup("provider").Value.String(), fs.Lookup("profile").Value.String(), fs.Lookup("stats").Value.String(), cmd.ArgsLenAtDash())
	}
	ask.Flags().StringP("provider", "p", "", "provider")
	ask.Flags().String("model", "", "model")
	ask.Flags().StringP("resume", "r", "", "resume session")
	ask.Flags().Lookup("resume").NoOptDefVal = " "
	ask.Flags().String("quoted", "one\ttwo\nthree", "quoted default")
	ask.Flags().IntP("max-turns", "n", 10, "max turns")
	ask.Flags().Float64("temp", 0.00001, "temperature")
	ask.Flags().Float32Var(new(float32), "ratio", 1e6, "ratio")
	ask.Flags().Duration("timeout", 30*time.Second, "request timeout")
	ask.Flags().StringArray("mcp-config", nil, "MCP configuration")
	ask.Flags().StringSlice("formats", []string{"comma,value", "plain"}, "formats")
	ask.Flags().Bool("old", false, "deprecated flag")
	must(ask.Flags().MarkDeprecated("old", "use --stats"))
	ask.Flags().Bool("stale", false, "stale")
	ask.Flags().Bool("refresh", false, "refresh")
	ask.MarkFlagsMutuallyExclusive("stale", "refresh")
	ask.Flags().String("dir", "", "directory")
	ask.Flags().Lookup("dir").DirOnly = true
	must(ask.MarkFlagFilename("mcp-config", "json", "yaml"))
	must(ask.RegisterFlagCompletionFunc("provider", func(_ *cli.Command, _ []string, prefix string) ([]string, cli.ShellCompDirective) {
		var out []string
		for _, candidate := range []string{"openai\tOpenAI model\nextra", "anthropic\tAnthropic model", "-dash-provider", "_activeHelp_ Choose a provider"} {
			if strings.HasPrefix(candidate, prefix) {
				out = append(out, candidate)
			}
		}
		return out, cli.ShellCompDirectiveNoFileComp | cli.ShellCompDirectiveNoSpace
	}))
	must(ask.RegisterFlagCompletionFunc("model", func(cmd *cli.Command, _ []string, _ string) ([]string, cli.ShellCompDirective) {
		if p, _ := cmd.Flags().GetString("provider"); p == "openai" {
			return []string{"gpt-6"}, cli.ShellCompDirectiveNoFileComp
		}
		return []string{"claude"}, cli.ShellCompDirectiveNoFileComp
	}))

	notify := &cli.Command{Use: "notify", Short: "Send notification", GroupID: "ops", ValidArgsFunction: cli.NoFileCompletions}
	telegram := &cli.Command{Use: "telegram", Short: "Telegram target", ValidArgsFunction: cli.NoFileCompletions, Run: noop}
	telegram.Flags().Int64("chat-id", 0, "chat ID")
	must(telegram.MarkFlagRequired("chat-id"))
	notify.AddCommand(telegram)
	root.AddCommand(ask, notify,
		&cli.Command{Use: "misc", Short: "Miscellaneous", ValidArgs: []string{"alpha\tFirst", "beta\tSecond"}, Args: cli.MatchAll(cli.RangeArgs(1, 2), cli.OnlyValidArgs), Run: noop},
		&cli.Command{Use: "secret", Hidden: true, Run: noop},
		&cli.Command{Use: "exec", Short: "Opaque operands", GroupID: "ops", DisableFlagParsing: true, Run: noop})
	return root
}

func noop(*cli.Command, []string) {}

func must(err error) {
	if err != nil {
		panic(err)
	}
}

type Case struct {
	Args   []string `json:"args"`
	Stdout string   `json:"stdout"`
	Stderr string   `json:"stderr"`
	Error  string   `json:"error"`
}

func main() {
	args := [][]string{
		{}, {"--help"}, {"--stats", "help", "a"}, {"ask", "-h"}, {"exec", "--help"}, {"--version"},
		{"--session-db", "ask", "--stats", "ask", "-popenai", "hello"}, {"question", "--resume", "hello"},
		{"ask", "-snp", "hi"}, {"ask", "--max-turns", "-1", "hello"}, {"ask", "--", "-1"},
		{"ask", "--old", "hello"}, {"ask", "--profile", "custom", "-p", "openai", "hello"},
		{"ask", "-1"}, {"ask", "-é"}, {"ask", "--provider"}, {"ask", "-p"}, {"ask", "---broken"}, {"ask", "--prov=x"},
		{"ask", "--stats=not-bool"}, {"ask", "--max-turns=08"}, {"ask", "--max-turns=999999999999999999999999"},
		{"ask", "--ratio=1e100"}, {"ask", "--temp=0x1p2", "hello"}, {"ask", "--temp=bad"},
		{"ask", "--timeout=2"}, {"ask", "--timeout=x"}, {"ask", "--timeout=2µz"},
		{"ask", "--formats=one,\"two"}, {"ask", "--formats=ab\"cd"},
		{"ask"}, {"ask", "one", "two"}, {"ask", "--stale", "--refresh"}, {"notify", "telegram"},
		{"notify", "telegram", "--chat-id=0"}, {"aski"}, {"help", "notfy"}, {"misc"}, {"misc", "ALPHA"}, {"misc", "alpha", "beta"},
	}
	for _, c := range [][]string{
		{}, {""}, {"a"}, {"help", "a"}, {"help", "notify", ""}, {"invalid", ""}, {"misc", ""}, {"misc", "alpha", ""},
		{"ask", "--prov"}, {"ask", "-"}, {"ask", "-p", "o"}, {"ask", "--provider="}, {"ask", "-sp=o"},
		{"ask", "--provider=openai", "--model", ""}, {"ask", "-popenai", "--model", ""},
		{"ask", "--max-turns", "-1", "--prov"}, {"ask", "--provider", "-"}, {"ask", "--mcp-config", ""}, {"ask", "--dir", ""},
		{"ask", "--old", "--mod"}, {"ask", "--bogus", ""}, {"ask", "--bogus=x"}, {"ask", "--", "--prov"},
		{"ask", "--help=false", "--prov"}, {"ask", "--stale", "--r"}, {"notify", "telegram", ""}, {"notify", "telegram", "hello"},
		{"notify", "telegram", "--chat-id=4", "--ch"}, {"exec", "--unknown", "--"},
	} {
		for _, request := range []string{cli.ShellCompRequestCmd, cli.ShellCompNoDescRequestCmd} {
			args = append(args, append([]string{request}, c...))
		}
	}
	cases := make([]Case, 0, len(args))
	for _, argv := range args {
		cmd := tree()
		var out, stderr bytes.Buffer
		cmd.SetOut(&out)
		cmd.SetErr(&stderr)
		cmd.SetArgs(argv)
		message := ""
		if err := cmd.Execute(); err != nil {
			message = err.Error()
		}
		cases = append(cases, Case{argv, out.String(), stderr.String(), message})
	}

	cmd := tree()
	scripts := make(map[string]string)
	for name, generate := range map[string]func(*bytes.Buffer) error{
		"bash":         func(w *bytes.Buffer) error { return cmd.GenBashCompletion(w) },
		"zsh":          func(w *bytes.Buffer) error { return cmd.GenZshCompletion(w) },
		"fish":         func(w *bytes.Buffer) error { return cmd.GenFishCompletion(w, true) },
		"fish-no-desc": func(w *bytes.Buffer) error { return cmd.GenFishCompletion(w, false) },
		"powershell":   func(w *bytes.Buffer) error { return cmd.GenPowerShellCompletionWithDesc(w) },
	} {
		var out bytes.Buffer
		must(generate(&out))
		scripts[name] = fmt.Sprintf("%x", sha256.Sum256(out.Bytes()))
	}
	must(json.NewEncoder(os.Stdout).Encode(map[string]any{"cases": cases, "scripts": scripts}))
}
