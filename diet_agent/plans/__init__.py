"""Meal plans for the diet agent: save / read / send a day's plan (PDF over
WhatsApp), and the 8 pm "what will you eat tomorrow?" job (question_job)."""
from diet_agent.plans.render import meal_table, nutrition_table, render_pdf
from diet_agent.plans.service import SupabasePlanService, plan_pdf_path

__all__ = ["SupabasePlanService", "meal_table", "nutrition_table", "render_pdf", "plan_pdf_path"]
