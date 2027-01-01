# Lanes: how data arrives and how to send it

"lanes" in services.json maps each input lane to the lanes you send. For each input lane, write the method in the "Arrives" column. For each output lane, call the line in the "Send" column. End every arriving method with self.preventDefault().

| Lane | Arrives | Send |
|---|---|---|
| text | writeText(self, text) with a str | self.instance.writeText(text) |
| table | writeTable(self, table) with a str (Markdown or JSON text) | self.instance.writeTable(text) |
| questions | writeQuestions(self, question) | self.instance.writeQuestions(q) |
| answers | writeAnswers(self, answer) | self.instance.writeAnswers(a) |
| documents | writeDocuments(self, documents) with a list | self.instance.writeDocuments(docs) |
| image | writeImage(self, action, mimeType, buffer) | forward_enriched_image(...) |
| audio | writeAudio(self, action, mimeType, buffer) | forward_enriched_audio(...) |

## Which lane to take

- A webhook sends text. A chat sends questions. parse turns an uploaded file into text, table, image and audio.
- An LLM takes questions and sends answers. response_text returns text; response_answers returns answers.
- For "text in, result out" use text in and text out (template web_api): it works after a webhook and before response_text.

## questions and answers

    from ai.common.schema import Answer, Question

    def writeQuestions(self, question):
        text = ' '.join(q.text for q in question.questions)   # what the user asked
        answer = Answer(expectJson=False)
        answer.setAnswer('You asked: ' + text)                # a str
        self.instance.writeAnswers(answer)
        self.preventDefault()

- For a JSON answer: Answer(expectJson=True), then answer.setAnswer({'words': 2}) with a dict or list.
- To read an answer: answer.getText(), or answer.getJson() when answer.isJson() is true.
- To send a question on: q = Question(), q.addQuestion('...'), self.instance.writeQuestions(q).

With "lanes": { "questions": ["answers"] } this node sits between a chat and response_answers with no LLM.

## documents

Each item has doc.page_content (its text) and doc.metadata. To change documents, edit page_content on the ones you got and send the same list on:

    def writeDocuments(self, documents):
        for doc in documents:
            doc.page_content = doc.page_content.strip()
        self.instance.writeDocuments(documents)
        self.preventDefault()

## image, audio, video

Copy writeImage from the image_info template without changing its shape; for audio rename it writeAudio. The file comes as BEGIN, WRITE (once or more), END. The buffer on BEGIN is a description, not file bytes.

To send a file you made (bytes in data):

    from ai.common.avi.descriptor import forward_enriched_image, forward_enriched_audio
    forward_enriched_image(self.instance, None, 'image/png', data, origin='generated')
    forward_enriched_audio(self.instance, None, 'audio/wav', data)

## More than one piece

- writeText can be called more than once for one input (a long file comes in parts). To work on the whole text, collect the parts and send in flush:

      buf = None

      def writeText(self, text):
          self.buf = (self.buf or '') + text
          self.preventDefault()

      def flush(self):
          text, self.buf = self.buf, None
          if text:
              self.instance.writeText(text.upper())

- flush may run more than once: send only what arrived since the last one, then empty the buffer, as above.
- A webhook's text comes in one piece, so the templates answer straight from writeText.
