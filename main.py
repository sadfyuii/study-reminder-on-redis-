from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional, List, Dict
import redis
import json
from datetime import datetime, date
from dateutil import parser
import threading
import time
import os

app = FastAPI(title="StudyReminder", description="Ежедневник с напоминаниями на Redis")

# Подключение к Redis
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", 6379))

redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)

# Модели данных
class TaskCreate(BaseModel):
    title: str
    description: Optional[str] = None
    deadline: Optional[str] = None  # Формат: DD/MM или DD/MM/YYYY
    priority: str = "medium"  # low, medium, high

class TaskUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    completed: Optional[bool] = None
    deadline: Optional[str] = None
    priority: Optional[str] = None

class Task(BaseModel):
    id: str
    title: str
    description: Optional[str]
    deadline: Optional[str]
    priority: str
    completed: bool
    created_at: str
    status: str  # active, expired, completed

# Вспомогательные функции
def parse_deadline(deadline_str: Optional[str]) -> Optional[datetime]:
    """Парсит дедлайн из формата DD/MM или DD/MM/YYYY"""
    if not deadline_str:
        return None
    
    try:
        # Пробуем формат DD/MM/YYYY
        if deadline_str.count('/') == 2:
            return datetime.strptime(deadline_str, "%d/%m/%Y")
        # Формат DD/MM (текущий год)
        elif deadline_str.count('/') == 1:
            current_year = datetime.now().year
            return datetime.strptime(f"{deadline_str}/{current_year}", "%d/%m/%Y")
    except ValueError:
        return None
    return None

def check_expired(task_id: str, deadline_str: Optional[str]) -> bool:
    """Проверяет, истёк ли дедлайн"""
    deadline = parse_deadline(deadline_str)
    if deadline and deadline < datetime.now():
        return True
    return False

def get_task_status(task_id: str, task_data: dict) -> str:
    """Определяет статус задачи"""
    if task_data.get("completed"):
        return "completed"
    if check_expired(task_id, task_data.get("deadline")):
        return "expired"
    return "active"

# API Endpoints

@app.on_event("startup")
async def startup_event():
    """При запуске: запускаем фоновый поток для очистки просроченных задач"""
    def cleanup_expired_tasks():
        while True:
            time.sleep(60)  # Проверяем каждую минуту
            try:
                keys = redis_client.keys("task:*")
                for key in keys:
                    task_id = key.replace("task:", "")
                    task_data = redis_client.hgetall(key)
                    if task_data and check_expired(task_id, task_data.get("deadline")):
                        # Помечаем как просроченную
                        redis_client.hset(key, "expired", "true")
                        print(f"⏰ Задача {task_id} просрочена!")
            except Exception as e:
                print(f"Ошибка в cleanup: {e}")
    
    thread = threading.Thread(target=cleanup_expired_tasks, daemon=True)
    thread.start()
    print("✅ StudyReminder запущен!")

@app.get("/")
async def root():
    return {
        "message": "StudyReminder - учебный ежедневник на Redis",
        "endpoints": {
            "GET /tasks": "Список всех задач",
            "GET /tasks/active": "Активные задачи",
            "GET /tasks/expired": "Просроченные задачи",
            "GET /tasks/completed": "Выполненные задачи",
            "POST /task": "Создать задачу",
            "GET /task/{task_id}": "Получить задачу",
            "PUT /task/{task_id}": "Обновить задачу",
            "DELETE /task/{task_id}": "Удалить задачу",
            "POST /task/{task_id}/remind": "Напомнить о задаче"
        }
    }

@app.post("/task")
async def create_task(task: TaskCreate):
    """Создать новую задачу"""
    task_id = str(redis_client.incr("task_counter"))
    key = f"task:{task_id}"
    
    task_data = {
        "id": task_id,
        "title": task.title,
        "description": task.description or "",
        "deadline": task.deadline or "",
        "priority": task.priority,
        "completed": "false",
        "created_at": datetime.now().isoformat(),
        "expired": "false"
    }
    
    redis_client.hset(key, mapping=task_data)
    
    # Добавляем в индекс по статусу
    redis_client.sadd("tasks:active", task_id)
    
    return {"status": "created", "task_id": task_id, "task": task_data}

@app.get("/tasks")
async def get_all_tasks():
    """Получить все задачи"""
    keys = redis_client.keys("task:*")
    tasks = []
    
    for key in keys:
        task_data = redis_client.hgetall(key)
        if task_data:
            task_data["completed"] = task_data.get("completed") == "true"
            task_data["status"] = get_task_status(task_data["id"], task_data)
            tasks.append(task_data)
    
    return {"tasks": tasks, "count": len(tasks)}

@app.get("/tasks/active")
async def get_active_tasks():
    """Получить активные (не просроченные и не выполненные) задачи"""
    active_ids = redis_client.smembers("tasks:active")
    tasks = []
    
    for task_id in active_ids:
        key = f"task:{task_id}"
        task_data = redis_client.hgetall(key)
        if task_data and task_data.get("completed") != "true":
            if not check_expired(task_id, task_data.get("deadline")):
                task_data["completed"] = task_data.get("completed") == "true"
                task_data["status"] = "active"
                tasks.append(task_data)
    
    return {"tasks": tasks, "count": len(tasks)}

@app.get("/tasks/expired")
async def get_expired_tasks():
    """Получить просроченные задачи"""
    keys = redis_client.keys("task:*")
    tasks = []
    
    for key in keys:
        task_data = redis_client.hgetall(key)
        if task_data and task_data.get("completed") != "true":
            if check_expired(task_data["id"], task_data.get("deadline")):
                task_data["completed"] = task_data.get("completed") == "true"
                task_data["status"] = "expired"
                tasks.append(task_data)
    
    return {"tasks": tasks, "count": len(tasks)}

@app.get("/tasks/completed")
async def get_completed_tasks():
    """Получить выполненные задачи"""
    keys = redis_client.keys("task:*")
    tasks = []
    
    for key in keys:
        task_data = redis_client.hgetall(key)
        if task_data and task_data.get("completed") == "true":
            task_data["completed"] = True
            task_data["status"] = "completed"
            tasks.append(task_data)
    
    return {"tasks": tasks, "count": len(tasks)}

@app.get("/task/{task_id}")
async def get_task(task_id: str):
    """Получить задачу по ID"""
    key = f"task:{task_id}"
    task_data = redis_client.hgetall(key)
    
    if not task_data:
        raise HTTPException(status_code=404, detail="Task not found")
    
    task_data["completed"] = task_data.get("completed") == "true"
    task_data["status"] = get_task_status(task_id, task_data)
    
    return task_data

@app.put("/task/{task_id}")
async def update_task(task_id: str, task_update: TaskUpdate):
    """Обновить задачу"""
    key = f"task:{task_id}"
    
    if not redis_client.exists(key):
        raise HTTPException(status_code=404, detail="Task not found")
    
    update_data = {}
    if task_update.title:
        update_data["title"] = task_update.title
    if task_update.description:
        update_data["description"] = task_update.description
    if task_update.completed is not None:
        update_data["completed"] = "true" if task_update.completed else "false"
        if task_update.completed:
            redis_client.srem("tasks:active", task_id)
            redis_client.sadd("tasks:completed", task_id)
        else:
            redis_client.sadd("tasks:active", task_id)
            redis_client.srem("tasks:completed", task_id)
    if task_update.deadline:
        update_data["deadline"] = task_update.deadline
    if task_update.priority:
        update_data["priority"] = task_update.priority
    
    if update_data:
        redis_client.hset(key, mapping=update_data)
    
    updated_task = redis_client.hgetall(key)
    updated_task["completed"] = updated_task.get("completed") == "true"
    
    return {"status": "updated", "task": updated_task}

@app.delete("/task/{task_id}")
async def delete_task(task_id: str):
    """Удалить задачу"""
    key = f"task:{task_id}"
    
    if not redis_client.exists(key):
        raise HTTPException(status_code=404, detail="Task not found")
    
    # Удаляем из индексов
    redis_client.srem("tasks:active", task_id)
    redis_client.srem("tasks:completed", task_id)
    redis_client.srem("tasks:expired", task_id)
    
    redis_client.delete(key)
    
    return {"status": "deleted", "task_id": task_id}

@app.post("/task/{task_id}/remind")
async def remind_task(task_id: str):
    """Напомнить о задаче (вернуть текст напоминания)"""
    key = f"task:{task_id}"
    task_data = redis_client.hgetall(key)
    
    if not task_data:
        raise HTTPException(status_code=404, detail="Task not found")
    
    task_data["completed"] = task_data.get("completed") == "true"
    status = get_task_status(task_id, task_data)
    
    if status == "completed":
        message = f"✅ Задача '{task_data['title']}' уже выполнена! Молодец!"
    elif status == "expired":
        deadline = task_data.get("deadline", "не указан")
        message = f"⚠️ Задача '{task_data['title']}' ПРОСРОЧЕНА! Дедлайн был {deadline}"
    else:
        deadline = task_data.get("deadline", "не указан")
        message = f"📚 Напоминание: '{task_data['title']}' нужно выполнить! Дедлайн: {deadline} Приоритет: {task_data['priority']}"
    
    return {"reminder": message, "task_id": task_id, "status": status}

@app.get("/stats")
async def get_stats():
    """Статистика по задачам"""
    all_tasks = await get_all_tasks()
    active = await get_active_tasks()
    expired = await get_expired_tasks()
    completed = await get_completed_tasks()
    
    return {
        "total": all_tasks["count"],
        "active": active["count"],
        "expired": expired["count"],
        "completed": completed["count"]
    }

@app.delete("/tasks/expired/clean")
async def clean_expired_tasks():
    """Удалить все просроченные задачи"""
    expired_tasks = await get_expired_tasks()
    deleted_count = 0
    
    for task in expired_tasks["tasks"]:
        await delete_task(task["id"])
        deleted_count += 1
    
    return {"status": "cleaned", "deleted_count": deleted_count}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
