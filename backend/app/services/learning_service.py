import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, delete, desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tables import (
    CourseAssignment,
    CourseQuestionBankItem,
    CourseQuiz,
    Document,
    Flashcard,
    LearningArtifact,
    Quiz,
    QuizAttempt,
)
from app.schemas import (
    FlashcardCreate,
    FlashcardUpdate,
    QuizAttemptRequest,
)
from app.services.chroma_service import ChromaService
from app.services.document_access import DocumentAccessService
from app.services.json_utils import parse_json_llm, to_json
from app.services.llm_client import LLMClient
from app.services.prompt_loader import load_prompt


class LearningService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def stream_summary(self, user_id: str, doc_id: str, kind: str, count: int):
        doc = await self._get_document(user_id, doc_id)
        context = await self._context(user_id, [doc_id])
        prompt_name = "summary_bullets" if kind == "bullets" else "summary_full"
        if prompt_name == "summary_bullets":
            system, cfg = load_prompt(prompt_name, document_title=doc.filename, count=count)
        else:
            system, cfg = load_prompt(prompt_name, document_title=doc.filename)
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"參考資料：\n{context}"},
        ]
        async for chunk in LLMClient(self.db).stream_chat(
            messages,
            temperature=cfg.get("temperature"),
            max_tokens=cfg.get("max_tokens"),
            feature="summary",
            user_id=user_id,
        ):
            yield chunk

    async def save_artifact(
        self, user_id: str, doc_id: str, kind: str, content: str
    ) -> LearningArtifact:
        await self._get_document(user_id, doc_id)
        artifact = LearningArtifact(user_id=user_id, doc_id=doc_id, kind=kind, content=content)
        self.db.add(artifact)
        await self.db.commit()
        await self.db.refresh(artifact)
        return artifact

    async def latest_artifact(self, user_id: str, doc_id: str, kind: str) -> LearningArtifact:
        artifact = (
            await self.db.execute(
                select(LearningArtifact)
                .where(
                    and_(
                        LearningArtifact.user_id == user_id,
                        LearningArtifact.doc_id == doc_id,
                        LearningArtifact.kind == kind,
                    )
                )
                .order_by(desc(LearningArtifact.created_at))
            )
        ).scalar_one_or_none()
        if artifact is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
        return artifact

    async def stream_mindmap(self, user_id: str, doc_id: str):
        doc = await self._get_document(user_id, doc_id)
        context = await self._context(user_id, [doc_id])
        system, cfg = load_prompt("mindmap", document_title=doc.filename)
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"參考資料：\n{context}"},
        ]
        async for chunk in LLMClient(self.db).stream_chat(
            messages,
            temperature=cfg.get("temperature"),
            max_tokens=cfg.get("max_tokens"),
            feature="mindmap",
            user_id=user_id,
        ):
            yield chunk

    async def stream_quiz(
        self,
        user_id: str,
        doc_ids: list[str],
        types: list[str],
        count: int,
        difficulty: str,
        course_id: str | None = None,
    ):
        if course_id:
            from app.services.courses_service import CoursesService

            await CoursesService(self.db).require_member(user_id, course_id)
            course_doc_ids = set(
                await CoursesService(self.db).course_document_ids(user_id, course_id)
            )
            if not set(doc_ids).issubset(course_doc_ids):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
                )
        else:
            await self._validate_documents(user_id, doc_ids)
        context = await self._context(user_id, doc_ids)
        system, cfg = load_prompt(
            "quiz_generate",
            types=", ".join(types),
            count=count,
            difficulty=difficulty,
        )
        messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": (
                    "請依照 system 指示，只回傳測驗 JSON object。\n\n"
                    "<reference_material>\n"
                    f"{context}\n"
                    "</reference_material>"
                ),
            },
        ]
        async for chunk in LLMClient(self.db).stream_chat(
            messages,
            temperature=cfg.get("temperature"),
            max_tokens=cfg.get("max_tokens"),
            response_format={"type": "json_object"},
            feature="quiz",
            user_id=user_id,
        ):
            yield chunk

    async def save_quiz(
        self,
        user_id: str,
        doc_ids: list[str],
        config: dict[str, Any],
        json_text: str,
        title: str | None = None,
        course_id: str | None = None,
        publish_to_course: bool = False,
        due_at: str | None = None,
        available_from: str | None = None,
        answer_visible_at: str | None = None,
        attempt_limit: int | None = None,
    ) -> Quiz:
        parsed = parse_json_llm(json_text)
        questions = parsed.get("questions", [])
        if not isinstance(questions, list):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Invalid quiz JSON"
            )
        questions = _normalize_quiz_questions(questions)
        if not questions:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Quiz generation returned no valid questions",
            )
        if course_id:
            from app.services.courses_service import CoursesService

            if publish_to_course:
                await CoursesService(self.db).require_role(
                    user_id, course_id, {"instructor", "ta"}
                )
            else:
                await CoursesService(self.db).require_member(user_id, course_id)
            course_doc_ids = set(
                await CoursesService(self.db).course_document_ids(user_id, course_id)
            )
            if not set(doc_ids).issubset(course_doc_ids):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
                )
        quiz = Quiz(
            user_id=user_id,
            course_id=course_id if publish_to_course else None,
            title=title or "AI 生成測驗",
            doc_ids=to_json(doc_ids),
            config=to_json(config),
            questions=to_json(questions),
        )
        self.db.add(quiz)
        await self.db.flush()
        if course_id and publish_to_course:
            course_quiz = CourseQuiz(
                course_id=course_id,
                quiz_id=quiz.id,
                created_by=user_id,
                title=title or quiz.title,
                due_at=due_at,
                available_from=available_from,
                answer_visible_at=answer_visible_at,
                attempt_limit=attempt_limit,
                status="published",
            )
            self.db.add(course_quiz)
            await self.db.flush()
            await self._sync_question_bank(course_quiz, quiz, questions, user_id)
        await self.db.commit()
        await self.db.refresh(quiz)
        return quiz

    async def list_quizzes(self, user_id: str) -> list[dict[str, Any]]:
        owned = (
            (
                await self.db.execute(
                    select(Quiz).where(Quiz.user_id == user_id).order_by(desc(Quiz.created_at))
                )
            )
            .scalars()
            .all()
        )
        course_quizzes = await self._visible_course_quizzes(user_id)
        by_id: dict[str, dict[str, Any]] = {row.id: self._quiz_out(row) for row in owned}
        for course_quiz, quiz in course_quizzes:
            item = self._quiz_out(
                quiz,
                include_answers=await self._answers_visible(user_id, course_quiz),
            )
            item["course_publication"] = self._course_quiz_out(course_quiz)
            answers_visible = await self._answers_visible(user_id, course_quiz)
            attempt_count = await self._attempt_count(user_id, quiz.id)
            latest_attempt = await self._latest_attempt(user_id, quiz.id)
            item["attempt_count"] = attempt_count
            item["latest_attempt"] = (
                self._attempt_summary_out(
                    latest_attempt,
                    questions=json.loads(quiz.questions),
                    include_answers=answers_visible,
                    attempt_count=attempt_count,
                )
                if latest_attempt
                else None
            )
            by_id[quiz.id] = item
        return sorted(by_id.values(), key=lambda item: str(item["created_at"]), reverse=True)

    async def get_quiz(self, user_id: str, quiz_id: str) -> dict[str, Any]:
        quiz = await self._get_quiz(user_id, quiz_id)
        data = self._quiz_out(quiz)
        course_quiz = await self._course_quiz_for_quiz(user_id, quiz_id)
        if course_quiz:
            data = self._quiz_out(
                quiz,
                include_answers=await self._answers_visible(user_id, course_quiz),
            )
            data["course_publication"] = self._course_quiz_out(course_quiz)
            answers_visible = await self._answers_visible(user_id, course_quiz)
            attempt_count = await self._attempt_count(user_id, quiz.id)
            latest_attempt = await self._latest_attempt(user_id, quiz.id)
            data["attempt_count"] = attempt_count
            data["latest_attempt"] = (
                self._attempt_summary_out(
                    latest_attempt,
                    questions=json.loads(quiz.questions),
                    include_answers=answers_visible,
                    attempt_count=attempt_count,
                )
                if latest_attempt
                else None
            )
        return data

    async def delete_quiz(self, user_id: str, quiz_id: str) -> None:
        quiz = (
            await self.db.execute(
                select(Quiz).where(and_(Quiz.id == quiz_id, Quiz.user_id == user_id))
            )
        ).scalar_one_or_none()
        if quiz is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found")
        await self.db.execute(delete(QuizAttempt).where(QuizAttempt.quiz_id == quiz.id))
        await self.db.execute(
            delete(CourseQuestionBankItem).where(CourseQuestionBankItem.quiz_id == quiz.id)
        )
        await self.db.execute(delete(CourseQuiz).where(CourseQuiz.quiz_id == quiz.id))
        await self.db.execute(
            update(CourseAssignment)
            .where(CourseAssignment.quiz_id == quiz.id)
            .values(quiz_id=None)
        )
        await self.db.delete(quiz)
        await self.db.commit()

    async def publish_quiz_to_course(
        self,
        user_id: str,
        course_id: str,
        quiz_id: str,
        title: str | None = None,
        due_at: str | None = None,
        available_from: str | None = None,
        answer_visible_at: str | None = None,
        attempt_limit: int | None = None,
        status_value: str | None = "published",
    ) -> dict[str, Any]:
        from app.services.courses_service import CoursesService

        await CoursesService(self.db).require_role(user_id, course_id, {"instructor", "ta"})
        quiz = (
            await self.db.execute(
                select(Quiz).where(and_(Quiz.id == quiz_id, Quiz.user_id == user_id))
            )
        ).scalar_one_or_none()
        if quiz is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found")
        course_doc_ids = set(await CoursesService(self.db).course_document_ids(user_id, course_id))
        if not set(json.loads(quiz.doc_ids)).issubset(course_doc_ids):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Quiz documents must be shared with this course first",
            )
        existing = (
            await self.db.execute(
                select(CourseQuiz).where(
                    and_(CourseQuiz.course_id == course_id, CourseQuiz.quiz_id == quiz_id)
                )
            )
        ).scalar_one_or_none()
        if existing:
            existing.title = title or existing.title
            existing.due_at = due_at
            existing.available_from = available_from
            existing.answer_visible_at = answer_visible_at
            existing.attempt_limit = attempt_limit
            existing.status = status_value
            course_quiz = existing
        else:
            course_quiz = CourseQuiz(
                course_id=course_id,
                quiz_id=quiz.id,
                created_by=user_id,
                title=title or quiz.title,
                due_at=due_at,
                available_from=available_from,
                answer_visible_at=answer_visible_at,
                attempt_limit=attempt_limit,
                status=status_value,
            )
            self.db.add(course_quiz)
            await self.db.flush()
        quiz.course_id = course_id
        if status_value == "published":
            await self._sync_question_bank(course_quiz, quiz, json.loads(quiz.questions), user_id)
        await self.db.commit()
        return self._course_quiz_out(course_quiz)

    async def update_course_quiz(
        self,
        user_id: str,
        course_id: str,
        course_quiz_id: str,
        title: str | None = None,
        due_at: str | None = None,
        available_from: str | None = None,
        answer_visible_at: str | None = None,
        attempt_limit: int | None = None,
        status_value: str = "published",
    ) -> dict[str, Any]:
        from app.services.courses_service import CoursesService

        await CoursesService(self.db).require_role(user_id, course_id, {"instructor", "ta"})
        course_quiz = (
            await self.db.execute(
                select(CourseQuiz).where(
                    and_(CourseQuiz.id == course_quiz_id, CourseQuiz.course_id == course_id)
                )
            )
        ).scalar_one_or_none()
        if course_quiz is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course quiz not found",
            )
        if title is not None:
            course_quiz.title = title
        course_quiz.due_at = due_at
        course_quiz.available_from = available_from
        course_quiz.answer_visible_at = answer_visible_at
        course_quiz.attempt_limit = attempt_limit
        if status_value is not None:
            course_quiz.status = status_value
        await self.db.commit()
        return self._course_quiz_out(course_quiz)

    async def course_quizzes(self, user_id: str, course_id: str) -> list[dict[str, Any]]:
        from app.services.courses_service import CoursesService

        await CoursesService(self.db).require_member(user_id, course_id)
        rows = (
            await self.db.execute(
                select(CourseQuiz, Quiz)
                .join(Quiz, Quiz.id == CourseQuiz.quiz_id)
                .where(and_(CourseQuiz.course_id == course_id, CourseQuiz.status == "published"))
                .order_by(desc(CourseQuiz.published_at))
            )
        ).all()
        items: list[dict[str, Any]] = []
        for course_quiz, quiz in rows:
            item = {
                **self._quiz_out(
                    quiz,
                    include_answers=await self._answers_visible(user_id, course_quiz),
                ),
                "course_publication": self._course_quiz_out(course_quiz),
            }
            attempt_count = await self._attempt_count(user_id, quiz.id)
            item["attempt_count"] = attempt_count
            latest_attempt = await self._latest_attempt(user_id, quiz.id)
            item["latest_attempt"] = (
                self._attempt_summary_out(
                    latest_attempt,
                    questions=json.loads(quiz.questions),
                    include_answers=await self._answers_visible(user_id, course_quiz),
                    attempt_count=attempt_count,
                )
                if latest_attempt
                else None
            )
            items.append(item)
        return items

    async def submit_quiz_attempt(
        self, user_id: str, quiz_id: str, body: QuizAttemptRequest
    ) -> dict[str, Any]:
        quiz = await self._get_quiz(user_id, quiz_id)
        course_quiz = await self._course_quiz_for_quiz(user_id, quiz_id)
        policy = await self._ensure_attempt_allowed(user_id, course_quiz)
        questions = json.loads(quiz.questions)
        score = _score_quiz(questions, body.answers)
        attempt = QuizAttempt(
            quiz_id=quiz.id,
            user_id=user_id,
            answers=to_json(body.answers),
            total_score=score,
            duration_sec=body.duration_sec,
        )
        self.db.add(attempt)
        await self.db.commit()
        await self.db.refresh(attempt)
        diagnostics = _quiz_diagnostics(
            questions,
            body.answers,
            include_answers=await self._answers_visible(user_id, course_quiz)
            if course_quiz
            else True,
        )
        return {
            "id": attempt.id,
            "quiz_id": quiz.id,
            "total_score": attempt.total_score,
            "completed_at": attempt.completed_at,
            "diagnostics": diagnostics,
            "policy": policy,
        }

    async def quiz_attempts(self, user_id: str, quiz_id: str) -> list[dict[str, Any]]:
        await self._get_quiz(user_id, quiz_id)
        attempts = (
            (
                await self.db.execute(
                    select(QuizAttempt)
                    .where(and_(QuizAttempt.user_id == user_id, QuizAttempt.quiz_id == quiz_id))
                    .order_by(desc(QuizAttempt.completed_at))
                )
            )
            .scalars()
            .all()
        )
        return [
            {
                "id": attempt.id,
                "quiz_id": attempt.quiz_id,
                "answers": json.loads(attempt.answers),
                "total_score": attempt.total_score,
                "duration_sec": attempt.duration_sec,
                "completed_at": attempt.completed_at,
            }
            for attempt in attempts
        ]

    async def wrongbook(self, user_id: str) -> list[dict[str, Any]]:
        quizzes = [quiz for quiz in (await self.list_quizzes(user_id)) if quiz.get("id")]
        result: list[dict[str, Any]] = []
        for quiz_data in quizzes:
            quiz = await self._get_quiz(user_id, str(quiz_data["id"]))
            course_quiz = await self._course_quiz_for_quiz(user_id, quiz.id)
            if course_quiz and not await self._answers_visible(user_id, course_quiz):
                continue
            latest_attempt = (
                await self.db.execute(
                    select(QuizAttempt)
                    .where(and_(QuizAttempt.user_id == user_id, QuizAttempt.quiz_id == quiz.id))
                    .order_by(desc(QuizAttempt.completed_at))
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_attempt is None:
                continue
            questions = json.loads(quiz.questions)
            answers = json.loads(latest_attempt.answers)
            doc_ids = json.loads(quiz.doc_ids)
            for idx, question in enumerate(questions):
                actual = _answer_for(answers, idx)
                if _answers_match(actual, question.get("answer"), question):
                    continue
                result.append(
                    {
                        "quiz_id": quiz.id,
                        "attempt_id": latest_attempt.id,
                        "question_index": idx,
                        "question": question.get("question"),
                        "answer": question.get("answer"),
                        "submitted_answer": actual,
                        "explanation": question.get("explanation"),
                        "doc_id": doc_ids[0] if doc_ids else None,
                        "source_page": _int_or_none(question.get("source_page")),
                        "completed_at": latest_attempt.completed_at,
                    }
                )
        return result[:50]

    async def create_flashcards_from_wrongbook(
        self,
        user_id: str,
        limit: int = 10,
        quiz_id: str | None = None,
    ) -> list[dict[str, Any]]:
        wrong_items = await self.wrongbook(user_id)
        if quiz_id:
            wrong_items = [item for item in wrong_items if item.get("quiz_id") == quiz_id]
        cards: list[Flashcard] = []
        for item in wrong_items[:limit]:
            question = str(item.get("question") or "").strip()
            answer = str(item.get("answer") or "").strip()
            if not question or not answer:
                continue
            back = answer
            explanation = str(item.get("explanation") or "").strip()
            if explanation:
                back = f"{answer}\n\n解析：{explanation}"
            card = Flashcard(
                user_id=user_id,
                doc_id=item.get("doc_id"),
                front=question,
                back=back,
                source_page=_int_or_none(item.get("source_page")),
            )
            self.db.add(card)
            cards.append(card)
        await self.db.commit()
        for card in cards:
            await self.db.refresh(card)
        return [self._flashcard_out(card) for card in cards]

    async def stream_flashcards(
        self,
        user_id: str,
        doc_ids: list[str],
        count: int,
        course_id: str | None = None,
    ):
        docs = await self._flashcard_documents(user_id, doc_ids, course_id)
        context = await self._context(user_id, doc_ids)
        document_title = docs[0].filename if len(docs) == 1 else f"{len(docs)} 份教材"
        system, cfg = load_prompt("flashcard_generate", document_title=document_title, count=count)
        messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": (
                    "請依照 system 指示，只回傳閃卡 JSON object。\n\n"
                    "<reference_material>\n"
                    f"{context}\n"
                    "</reference_material>"
                ),
            },
        ]
        async for chunk in LLMClient(self.db).stream_chat(
            messages,
            temperature=cfg.get("temperature"),
            max_tokens=cfg.get("max_tokens"),
            response_format={"type": "json_object"},
            feature="flashcards",
            user_id=user_id,
        ):
            yield chunk

    async def save_flashcards(
        self,
        user_id: str,
        doc_ids: list[str],
        json_text: str,
    ) -> list[Flashcard]:
        parsed = parse_json_llm(json_text)
        cards = parsed.get("cards", [])
        if not isinstance(cards, list):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Invalid flashcard JSON"
            )
        result: list[Flashcard] = []
        default_doc_id = doc_ids[0] if len(doc_ids) == 1 else None
        allowed_doc_ids = set(doc_ids)
        for card in cards:
            if not isinstance(card, dict):
                continue
            source_doc_id = card.get("doc_id")
            doc_id = source_doc_id if source_doc_id in allowed_doc_ids else default_doc_id
            front = str(card.get("front", "")).strip()
            back = str(card.get("back", "")).strip()
            if not front or not back:
                continue
            flashcard = Flashcard(
                user_id=user_id,
                doc_id=doc_id,
                front=front,
                back=back,
                source_page=card.get("source_page"),
            )
            self.db.add(flashcard)
            result.append(flashcard)
        if not result:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Flashcard generation returned no valid cards",
            )
        await self.db.commit()
        return result

    async def list_flashcards(self, user_id: str) -> list[dict[str, Any]]:
        cards = (
            (
                await self.db.execute(
                    select(Flashcard)
                    .where(Flashcard.user_id == user_id)
                    .order_by(Flashcard.next_review)
                )
            )
            .scalars()
            .all()
        )
        return [self._flashcard_out(card) for card in cards]

    async def create_flashcard(self, user_id: str, body: FlashcardCreate) -> dict[str, Any]:
        if body.doc_id:
            await self._get_document(user_id, body.doc_id)
        card = Flashcard(
            user_id=user_id,
            doc_id=body.doc_id,
            front=body.front,
            back=body.back,
            source_page=body.source_page,
        )
        self.db.add(card)
        await self.db.commit()
        await self.db.refresh(card)
        return self._flashcard_out(card)

    async def update_flashcard(
        self, user_id: str, card_id: str, body: FlashcardUpdate
    ) -> dict[str, Any]:
        card = await self._get_flashcard(user_id, card_id)
        if body.front is not None:
            card.front = body.front
        if body.back is not None:
            card.back = body.back
        if body.source_page is not None:
            card.source_page = body.source_page
        await self.db.commit()
        return self._flashcard_out(card)

    async def delete_flashcard(self, user_id: str, card_id: str) -> None:
        card = await self._get_flashcard(user_id, card_id)
        await self.db.delete(card)
        await self.db.commit()

    async def review_flashcard(self, user_id: str, card_id: str, quality: int) -> dict[str, Any]:
        card = await self._get_flashcard(user_id, card_id)
        if quality < 3:
            card.repetition = 0
            card.interval_days = 1
        else:
            if card.repetition == 0:
                card.interval_days = 1
            elif card.repetition == 1:
                card.interval_days = 6
            else:
                card.interval_days = max(1, round(card.interval_days * card.ease_factor))
            card.repetition += 1
        card.ease_factor = max(
            1.3, card.ease_factor + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02))
        )
        card.next_review = (datetime.now(UTC) + timedelta(days=card.interval_days)).isoformat()
        await self.db.commit()
        return self._flashcard_out(card)

    async def require_generation_documents(
        self, user_id: str, doc_ids: list[str], course_id: str | None = None
    ) -> list[Document]:
        """背景生成任務排入佇列前，先確認使用者能存取所有選定文件。"""
        return await self._flashcard_documents(user_id, doc_ids, course_id)

    async def _flashcard_documents(
        self,
        user_id: str,
        doc_ids: list[str],
        course_id: str | None,
    ) -> list[Document]:
        if course_id:
            from app.services.courses_service import CoursesService

            await CoursesService(self.db).require_member(user_id, course_id)
            course_doc_ids = set(
                await CoursesService(self.db).course_document_ids(user_id, course_id)
            )
            if not set(doc_ids).issubset(course_doc_ids):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
                )
            docs = (
                (
                    await self.db.execute(
                        select(Document).where(
                            and_(Document.id.in_(doc_ids), Document.status == "ready")
                        )
                    )
                )
                .scalars()
                .all()
            )
            if set(doc.id for doc in docs) != set(doc_ids):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
                )
            return docs
        return await self._validate_documents(user_id, doc_ids)

    async def _context(self, user_id: str, doc_ids: list[str]) -> str:
        shared_doc_ids = await DocumentAccessService(self.db).shared_doc_ids(user_id, doc_ids)
        chunks = await ChromaService().get_document_chunks(user_id, doc_ids, shared_doc_ids)
        text = "\n\n".join(
            f"[{idx}] {item['metadata'].get('filename')} 第 {item['metadata'].get('page_num')} 頁\n{item['text']}"
            for idx, item in enumerate(chunks, 1)
        )
        return text[:14000] or "目前沒有可用的參考資料。"

    async def _validate_documents(self, user_id: str, doc_ids: list[str]) -> list[Document]:
        docs = (
            (
                await self.db.execute(
                    select(Document).where(
                        and_(
                            Document.id.in_(doc_ids),
                            DocumentAccessService(self.db).accessible_document_condition(user_id),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        if set(doc.id for doc in docs) != set(doc_ids):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
        return list(docs)

    async def _get_document(self, user_id: str, doc_id: str) -> Document:
        doc = (
            await self.db.execute(
                select(Document).where(
                    and_(
                        Document.id == doc_id,
                        DocumentAccessService(self.db).accessible_document_condition(user_id),
                    )
                )
            )
        ).scalar_one_or_none()
        if doc is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
        return doc

    async def _get_quiz(self, user_id: str, quiz_id: str) -> Quiz:
        quiz = (await self.db.execute(select(Quiz).where(Quiz.id == quiz_id))).scalar_one_or_none()
        if quiz is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found")
        if quiz.user_id == user_id:
            return quiz
        visible = await self._course_quiz_for_quiz(user_id, quiz_id)
        if visible:
            return quiz
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found")

    async def _course_quiz_for_quiz(self, user_id: str, quiz_id: str) -> CourseQuiz | None:
        from app.models.tables import CourseMember

        return (
            await self.db.execute(
                select(CourseQuiz)
                .join(CourseMember, CourseMember.course_id == CourseQuiz.course_id)
                .where(
                    and_(
                        CourseQuiz.quiz_id == quiz_id,
                        CourseQuiz.status == "published",
                        CourseMember.user_id == user_id,
                    )
                )
            )
        ).scalar_one_or_none()

    async def _visible_course_quizzes(self, user_id: str) -> list[tuple[CourseQuiz, Quiz]]:
        from app.models.tables import CourseMember

        return (
            await self.db.execute(
                select(CourseQuiz, Quiz)
                .join(Quiz, Quiz.id == CourseQuiz.quiz_id)
                .join(CourseMember, CourseMember.course_id == CourseQuiz.course_id)
                .where(and_(CourseMember.user_id == user_id, CourseQuiz.status == "published"))
                .order_by(desc(CourseQuiz.published_at))
            )
        ).all()

    async def _latest_attempt(self, user_id: str, quiz_id: str) -> QuizAttempt | None:
        return (
            await self.db.execute(
                select(QuizAttempt)
                .where(and_(QuizAttempt.user_id == user_id, QuizAttempt.quiz_id == quiz_id))
                .order_by(desc(QuizAttempt.completed_at))
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _attempt_count(self, user_id: str, quiz_id: str) -> int:
        return int(
            (
                await self.db.execute(
                    select(func.count())
                    .select_from(QuizAttempt)
                    .where(and_(QuizAttempt.user_id == user_id, QuizAttempt.quiz_id == quiz_id))
                )
            ).scalar_one()
            or 0
        )

    async def _get_flashcard(self, user_id: str, card_id: str) -> Flashcard:
        card = (
            await self.db.execute(
                select(Flashcard).where(and_(Flashcard.user_id == user_id, Flashcard.id == card_id))
            )
        ).scalar_one_or_none()
        if card is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flashcard not found")
        return card

    async def _sync_question_bank(
        self,
        course_quiz: CourseQuiz,
        quiz: Quiz,
        questions: list[dict[str, Any]],
        user_id: str,
    ) -> None:
        existing_items = (
            (
                await self.db.execute(
                    select(CourseQuestionBankItem).where(
                        and_(
                            CourseQuestionBankItem.course_id == course_quiz.course_id,
                            CourseQuestionBankItem.quiz_id == quiz.id,
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        by_index = {item.question_index: item for item in existing_items}
        seen_indexes: set[int] = set()
        for index, question in enumerate(questions):
            seen_indexes.add(index)
            item = by_index.get(index)
            question_json = to_json(question)
            question_type = str(question.get("type") or question.get("kind") or "").strip() or None
            if item is None:
                self.db.add(
                    CourseQuestionBankItem(
                        course_id=course_quiz.course_id,
                        course_quiz_id=course_quiz.id,
                        quiz_id=quiz.id,
                        question_index=index,
                        question_type=question_type,
                        question_json=question_json,
                        created_by=user_id,
                        status="approved",
                        reviewed_by=user_id,
                        reviewed_at=datetime.now(UTC).isoformat(),
                    )
                )
            else:
                item.course_quiz_id = course_quiz.id
                item.question_type = question_type
                item.question_json = question_json
                if item.status == "draft":
                    item.status = "approved"
                    item.reviewed_by = user_id
                    item.reviewed_at = datetime.now(UTC).isoformat()
                item.updated_at = datetime.now(UTC).isoformat()
        for item in existing_items:
            if item.question_index not in seen_indexes and item.status != "archived":
                item.status = "archived"
                item.updated_at = datetime.now(UTC).isoformat()

    def _quiz_out(self, quiz: Quiz, include_answers: bool = True) -> dict[str, Any]:
        questions = json.loads(quiz.questions)
        if not include_answers:
            questions = [_without_answers(question) for question in questions]
        return {
            "id": quiz.id,
            "user_id": quiz.user_id,
            "title": quiz.title,
            "course_id": quiz.course_id,
            "doc_ids": json.loads(quiz.doc_ids),
            "config": json.loads(quiz.config),
            "questions": questions,
            "created_at": quiz.created_at,
        }

    def _course_quiz_out(self, course_quiz: CourseQuiz) -> dict[str, Any]:
        return {
            "id": course_quiz.id,
            "course_id": course_quiz.course_id,
            "quiz_id": course_quiz.quiz_id,
            "title": course_quiz.title,
            "status": course_quiz.status,
            "due_at": course_quiz.due_at,
            "available_from": course_quiz.available_from,
            "answer_visible_at": course_quiz.answer_visible_at,
            "attempt_limit": course_quiz.attempt_limit,
            "published_at": course_quiz.published_at,
            "created_by": course_quiz.created_by,
        }

    async def _ensure_attempt_allowed(
        self,
        user_id: str,
        course_quiz: CourseQuiz | None,
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        if course_quiz is None:
            return {"is_course_quiz": False, "is_late": False, "attempt_number": None}
        if course_quiz.available_from and _parse_datetime(course_quiz.available_from) > now:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Quiz is not available yet",
            )
        attempt_count = (
            (
                await self.db.execute(
                    select(QuizAttempt).where(
                        and_(
                            QuizAttempt.user_id == user_id,
                            QuizAttempt.quiz_id == course_quiz.quiz_id,
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        effective_attempt_limit = course_quiz.attempt_limit or 1
        if len(attempt_count) >= effective_attempt_limit:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Attempt limit reached",
            )
        is_late = bool(course_quiz.due_at and _parse_datetime(course_quiz.due_at) < now)
        return {
            "is_course_quiz": True,
            "is_late": is_late,
            "attempt_number": len(attempt_count) + 1,
            "attempt_limit": effective_attempt_limit,
            "due_at": course_quiz.due_at,
        }

    async def _answers_visible(self, user_id: str, course_quiz: CourseQuiz) -> bool:
        if await self._can_manage_course_quiz(user_id, course_quiz):
            return True
        if not course_quiz.answer_visible_at:
            return True
        try:
            return _parse_datetime(course_quiz.answer_visible_at) <= datetime.now(UTC)
        except ValueError:
            return True

    async def _can_manage_course_quiz(self, user_id: str, course_quiz: CourseQuiz) -> bool:
        from app.models.tables import Course, CourseMember

        row = (
            await self.db.execute(
                select(Course, CourseMember)
                .join(CourseMember, CourseMember.course_id == Course.id)
                .where(and_(Course.id == course_quiz.course_id, CourseMember.user_id == user_id))
            )
        ).one_or_none()
        if row is None:
            return False
        course, member = row
        return course.owner_id == user_id or member.role in {"instructor", "ta"}

    def _attempt_summary_out(
        self,
        attempt: QuizAttempt,
        questions: list[dict[str, Any]] | None = None,
        include_answers: bool = True,
        attempt_count: int | None = None,
    ) -> dict[str, Any]:
        answers = json.loads(attempt.answers)
        result = {
            "id": attempt.id,
            "quiz_id": attempt.quiz_id,
            "answers": answers,
            "total_score": attempt.total_score,
            "duration_sec": attempt.duration_sec,
            "completed_at": attempt.completed_at,
        }
        if attempt_count is not None:
            result["attempt_count"] = attempt_count
        if questions is not None:
            result["diagnostics"] = _quiz_diagnostics(
                questions,
                answers,
                include_answers=include_answers,
            )
        return result

    def _flashcard_out(self, card: Flashcard) -> dict[str, Any]:
        return {
            "id": card.id,
            "doc_id": card.doc_id,
            "front": card.front,
            "back": card.back,
            "source_page": card.source_page,
            "repetition": card.repetition,
            "ease_factor": card.ease_factor,
            "interval_days": card.interval_days,
            "next_review": card.next_review,
            "created_at": card.created_at,
        }


def _score_quiz(questions: list[dict[str, Any]], answers: dict[str, Any] | list[Any]) -> float:
    if not questions:
        return 0.0
    correct = 0
    for idx, question in enumerate(questions):
        actual = _answer_for(answers, idx)
        if _answers_match(actual, question.get("answer"), question):
            correct += 1
    return correct / len(questions)


def _normalize_quiz_questions(questions: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for raw in questions:
        if not isinstance(raw, dict):
            continue
        question = dict(raw)
        question_text = str(question.get("question") or question.get("prompt") or "").strip()
        if not question_text:
            continue
        question["question"] = question_text
        options = _normalize_quiz_options(question)
        if options:
            if len(options) != 4 or len({_normalize_answer_text(option) for option in options}) != 4:
                continue
            question["type"] = str(question.get("type") or "MC")
            question["options"] = options
            question["answer"] = _canonical_option_answer(
                question.get("answer", question.get("correct_answer")),
                options,
            )
            if str(question.get("answer") or "") not in options:
                continue
        elif "correct_answer" in question and "answer" not in question:
            question["answer"] = question.get("correct_answer")
        if "explanation" not in question and "rationale" in question:
            question["explanation"] = question.get("rationale")
        if not str(question.get("explanation") or "").strip():
            continue
        normalized.append(question)
    return normalized


def _normalize_quiz_options(question: dict[str, Any]) -> list[str]:
    raw_options = question.get("options")
    if isinstance(raw_options, list):
        return [str(option).strip() for option in raw_options if str(option).strip()]
    if isinstance(raw_options, dict):
        return [
            f"{key}. {value}".strip()
            for key, value in raw_options.items()
            if str(value).strip()
        ]
    options = []
    for key in ("A", "B", "C", "D"):
        value = question.get(key)
        if value is not None and str(value).strip():
            options.append(f"{key}. {value}")
    return options


def _canonical_option_answer(answer: Any, options: list[str]) -> Any:
    if answer is None:
        return answer
    answer_candidates = _answer_candidates(answer, {"options": options})
    for index, option in enumerate(options):
        option_candidates = _answer_candidates(option, {"options": options})
        option_candidates.add(_option_label_for_index(index).lower())
        if answer_candidates & option_candidates:
            return option
    return answer


def _answer_for(answers: dict[str, Any] | list[Any], index: int) -> Any:
    if isinstance(answers, dict):
        return answers.get(str(index), answers.get(index))
    return answers[index] if index < len(answers) else None


def _answers_match(actual: Any, expected: Any, question: dict[str, Any] | None = None) -> bool:
    if actual is None:
        return False
    actual_candidates = _answer_candidates(actual, question)
    expected_candidates = _answer_candidates(expected, question)
    return bool(actual_candidates & expected_candidates)


def _answer_candidates(value: Any, question: dict[str, Any] | None = None) -> set[str]:
    if value is None:
        return set()
    text = str(value).strip()
    if not text:
        return set()
    candidates = {_normalize_answer_text(text)}
    label = _answer_label(text)
    if label:
        candidates.add(label.lower())
    if question:
        options = question.get("options")
        if isinstance(options, list):
            for index, option in enumerate(options):
                option_text = str(option).strip()
                option_label = _option_label_for_index(index)
                option_prefix = _answer_label(option_text)
                option_body = _strip_option_prefix(option_text)
                if _normalize_answer_text(text) in {
                    option_label.lower(),
                    _normalize_answer_text(option_text),
                    _normalize_answer_text(option_body),
                } or (label and label.lower() == option_label.lower()) or (
                    label and option_prefix and label.upper() == option_prefix.upper()
                ):
                    candidates.update(
                        {
                            option_label.lower(),
                            _normalize_answer_text(option_text),
                            _normalize_answer_text(option_body),
                        }
                    )
    return {candidate for candidate in candidates if candidate}


def _answer_label(text: str) -> str | None:
    stripped = text.strip()
    if len(stripped) == 1 and stripped.upper() in {"A", "B", "C", "D"}:
        return stripped.upper()
    if len(stripped) >= 2 and stripped[0].upper() in {"A", "B", "C", "D"} and stripped[1] in {
        ".",
        "．",
        ")",
        "）",
        "、",
        ":",
        "：",
    }:
        return stripped[0].upper()
    return None


def _strip_option_prefix(text: str) -> str:
    stripped = text.strip()
    label = _answer_label(stripped)
    if label and len(stripped) > 1 and stripped[1] in {".", "．", ")", "）", "、", ":", "："}:
        return stripped[2:].strip()
    return stripped


def _normalize_answer_text(text: str) -> str:
    return " ".join(_strip_option_prefix(text).strip().lower().split())


def _option_label_for_index(index: int) -> str:
    labels = ["A", "B", "C", "D"]
    return labels[index] if index < len(labels) else str(index + 1)


def _quiz_diagnostics(
    questions: list[dict[str, Any]],
    answers: dict[str, Any] | list[Any],
    include_answers: bool = True,
) -> list[dict[str, Any]]:
    diagnostics = []
    for index, question in enumerate(questions):
        actual = _answer_for(answers, index)
        expected = question.get("answer")
        is_correct = _answers_match(actual, expected, question)
        diagnostics.append(
            {
                "question_index": index,
                "question": question.get("question") or question.get("prompt"),
                "submitted_answer": actual,
                "answer": expected if include_answers else None,
                "is_correct": is_correct,
                "explanation": question.get("explanation") if include_answers else None,
                "source_page": _int_or_none(question.get("source_page")),
            }
        )
    return diagnostics


def _without_answers(question: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in question.items()
        if key not in {"answer", "correct_answer", "explanation", "rationale"}
    }


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_datetime(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
