# Working with Ody

1. Give OpenCode the current requirement using `/ody/start`.
2. Review the saved story and choose the first useful checkpoint.
3. Prepare the next plan with `/ody/checkpoint`. Discuss its behavior, design
   and evidence before approving the exact story and checkpoint.
4. Run `/ody/build` after approval. Check the observed result and Git candidate
   with `/ody/review`.
5. Accept the exact reviewed checkpoint once its evidence is sufficient.
6. Run the story end-to-end check. Prepare the story PR, inspect CI and the
   reviewed head, and ask the owner before merging.

The owner runs approval and acceptance interactively. The command previews
the exact target and the decision before any change.

```sh
ody-mcp approve-story --state <db> --story <id> --revision <n>
ody-mcp approve-checkpoint --state <db> --checkpoint <id>
ody-mcp accept-implementation --state <db> --candidate <id> --checkpoint <id>
```

Use `/ody/resume` or the local board to recover progress in a fresh chat. The
native Story graph view and terminal story diagram show recorded dependencies.
The Delivery files view shows a consumer project's Markdown records.
