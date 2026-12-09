from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SelectField, SubmitField
from wtforms.validators import DataRequired, Email, EqualTo, Length, Regexp


class RegistrationForm(FlaskForm):
    name = StringField('Full Name', validators=[
        DataRequired(message='Full name is required.'),
        Length(min=2, max=120, message='Name must be between 2 and 120 characters.')
    ])
    email = StringField('Email Address', validators=[
        DataRequired(message='Email is required.'),
        Email(message='Please enter a valid email address.'),
        Length(max=150)
    ])
    phone = StringField('Phone Number', validators=[
        DataRequired(message='Phone number is required.'),
        Regexp(r'^[0-9+\-\s()]{7,20}$', message='Please enter a valid phone number.')
    ])
    role = SelectField('Role', choices=[
        ('elderly', 'Elderly User'),
        ('caregiver', 'Caregiver')
    ], validators=[DataRequired()])
    language = SelectField('Preferred Language', choices=[
        ('en', 'English'),
        ('ml', 'മലയാളം (Malayalam)')
    ], default='en')
    password = PasswordField('Password', validators=[
        DataRequired(message='Password is required.'),
        Length(min=6, max=128, message='Password must be at least 6 characters.')
    ])
    confirm_password = PasswordField('Confirm Password', validators=[
        DataRequired(message='Please confirm your password.'),
        EqualTo('password', message='Passwords must match.')
    ])
    submit = SubmitField('Create Account')


class LoginForm(FlaskForm):
    email = StringField('Email Address', validators=[
        DataRequired(message='Email is required.'),
        Email(message='Please enter a valid email address.')
    ])
    password = PasswordField('Password', validators=[
        DataRequired(message='Password is required.')
    ])
    submit = SubmitField('Log In')
