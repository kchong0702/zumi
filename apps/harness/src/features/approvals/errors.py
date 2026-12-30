class ApprovalNotWaiting(Exception):
    def __init__(self, approval_id: str) -> None:
        """Names the approval that was already settled"""
        super().__init__(f"approval {approval_id} no longer waits")
        self.approval_id = approval_id
