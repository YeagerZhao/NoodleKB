class KnowledgeError(Exception):
    """可预期的资料错误；由接口层展示，不携带数据库或磁盘细节。"""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
