from typing import TypedDict, List, Dict, Optional, Any
from enum import Enum

class AgentStep(str, Enum):
    """Possible steps in the agent workflow"""
    START = "start"
    ANALYZE_ISSUE = "analyze_issue"
    EXPLORE_CODEBASE = "explore_codebase"
    IMPLEMENT_FIX = "implement_fix"
    WRITE_TESTS = "write_tests"
    VALIDATE = "validate"
    PRESENT_RESULTS = "present_results"
    DONE = "done"
    ERROR = "error"
    AWAIT_HUMAN = "await_human"

class AgentState(TypedDict):
    """State shared across all agents in the graph"""
    
    # Input
    issue_url: Optional[str]
    repo_url: Optional[str]
    issue_description: Optional[str]
    issue_title: Optional[str]
    
    # Codebase context
    repo_path: Optional[str]
    relevant_files: List[str]
    file_contents: Dict[str, str]
    code_structure: Dict[str, Any]
    
    # Work products
    analysis: Optional[str]
    implementation_plan: Optional[str]
    code_changes: Dict[str, str]  # filename -> new content
    test_code: Optional[str]
    test_results: Optional[Dict[str, Any]]
    
    # Validation
    validation_passed: bool
    errors: List[str]
    
    # Workflow control
    current_step: AgentStep
    next_step: Optional[AgentStep]
    human_input_needed: bool
    human_question: Optional[str]
    human_response: Optional[str]
    
    # Metadata
    messages: List[Dict[str, str]]  # Log of what happened
    retry_count: int
    max_retries: int

def create_initial_state() -> AgentState:
    """Create a fresh state with default values"""
    return {
        "issue_url": None,
        "repo_url": None,
        "issue_description": None,
        "issue_title": None,
        "repo_path": None,
        "relevant_files": [],
        "file_contents": {},
        "code_structure": {},
        "analysis": None,
        "implementation_plan": None,
        "code_changes": {},
        "test_code": None,
        "test_results": None,
        "validation_passed": False,
        "errors": [],
        "current_step": AgentStep.START,
        "next_step": None,
        "human_input_needed": False,
        "human_question": None,
        "human_response": None,
        "messages": [],
        "retry_count": 0,
        "max_retries": 3
    }