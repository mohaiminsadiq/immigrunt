# Samples

Output of an end-to-end run. **All data is fictional** ("Elena Rivera" does not exist).

- `N-400_Rivera.pdf`: the filled N-400, produced by the review screen's Download button.
- `N-400_Rivera.request.json`: the exact profile and answers the UI sent to `/api/forms/n-400/fill`. Regenerate the PDF with:

  ```bash
  curl -X POST -H "Content-Type: application/json" --data-binary @samples/N-400_Rivera.request.json \
       http://127.0.0.1:8000/api/forms/n-400/fill -o samples/N-400_Rivera.pdf
  ```

How it was produced (Qwen3-VL 4B through Ollama):

1. Uploaded four synthetic documents through the UI: an intake questionnaire (.docx), a pay stub (text PDF), a scanned employment letter (image-only PDF) and a phone photo of a lease (.jpg).
2. The model extracted identity, address history, marriage, child, employment and travel data. A reviewer then:
   - resolved the given-name conflict ("Elena S." vs "Elena");
   - entered fields the model missed or the documents lack: middle name, maiden name, phone, email, height/weight/eye/hair color, child's residence, A-Number and sex;
   - answered the Part 1–2 questions.
3. Ethnicity, race, Part 9 and signatures are intentionally left for the applicant.
